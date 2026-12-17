//! 缓存段上的精确区间扫描、窗口边界锚点解码与时间戳二分查找。

use std::fs::File;
use std::path::Path;
use std::sync::Arc;

use super::outlier::{median_small, OutlierFilter, SpikeRing};
use super::pyramid::{f32_max_cover, f32_min_cover, BucketAgg, CoarseTimeIndex, Level};
use super::time_axis::from_raw_seconds;
use super::ViewDiag;
use crate::decoder::{decode_signal_bytes_opt, SignalPlan};
use crate::error::CoreError;
use crate::exporter::TimeFormat;
use crate::frame_cache::{self, CachedMessageMeta};

/// 从 `start_index` 起沿 `step`（-1 向左，+1 向右）探测最近一条有效样本作为窗口边界锚点。
/// 普通信号在首帧即命中（1 次读盘）；多路复用信号最多向前/后扫描 16 帧。
#[allow(clippy::too_many_arguments)]
pub(super) fn decode_neighbor_anchors(
    file: &File,
    message: &CachedMessageMeta,
    signals: &[Arc<SignalPlan>],
    filters: &[Option<OutlierFilter>],
    start_index: u64,
    step: i64,
    raw_min: f64,
    format: TimeFormat,
    diag: &mut ViewDiag,
) -> Vec<Option<(f64, f64)>> {
    const MAX_PROBE: u64 = 16;
    let mut anchors: Vec<Option<(f64, f64)>> = vec![None; signals.len()];
    if signals.is_empty() || message.frames == 0 {
        return anchors;
    }
    let path = Path::new(&message.file);
    let mut remaining = signals.len();
    for offset in 0..MAX_PROBE {
        let index = if step < 0 {
            match start_index.checked_sub(offset) {
                Some(idx) => idx,
                None => break,
            }
        } else {
            let idx = start_index.saturating_add(offset);
            if idx >= message.frames {
                break;
            }
            idx
        };
        let record = match frame_cache::read_record_at_file(file, message, index, path) {
            Ok(rec) => rec,
            Err(err) => {
                diag.record(format!("{}（{}）", err.message, message.file));
                break;
            }
        };
        let display_t = from_raw_seconds(record.timestamp, raw_min, format);
        if !display_t.is_finite() {
            continue;
        }
        for (sig_idx, signal) in signals.iter().enumerate() {
            if anchors[sig_idx].is_some() {
                continue;
            }
            let flt = filters.get(sig_idx).and_then(|f| f.as_ref());
            let decoded = if message.stride as usize == frame_cache::SCALAR_F64_STRIDE {
                frame_cache::decode_cached_record(message, signal, &record)
            } else {
                let data_len = record.data_len.min(record.dlc as usize);
                match decode_signal_bytes_opt(signal, record.dlc, &record.payload[..data_len]) {
                    Ok(Some(value)) if value.is_finite() => Some(value),
                    Ok(_) => None,
                    Err(err) => {
                        diag.record(format!(
                            "解码 Ch{}/{} 失败：{}（{}）",
                            message.channel, signal.name, err.message, message.file
                        ));
                        None
                    }
                }
            };
            let Some(value) = decoded else {
                continue;
            };
            if let Some(f) = flt {
                if !f.accept_point(value) {
                    continue;
                }
                if let OutlierFilter::Spike { threshold } = *f {
                    // 校验局部 ±2 邻域中值，避免边界锚点吸附到异常毛刺上
                    let ctx_lo = index.saturating_sub(2);
                    let ctx_hi = (index + 3).min(message.frames);
                    let ctx_cnt = ctx_hi.saturating_sub(ctx_lo) as usize;
                    if let Ok(ctx_recs) =
                        frame_cache::read_records_range_file(file, message, ctx_lo, ctx_cnt, path)
                    {
                        let mut nb = [0.0f64; 5];
                        let mut nb_len = 0usize;
                        for r in &ctx_recs {
                            let v_opt = if message.stride as usize == frame_cache::SCALAR_F64_STRIDE
                            {
                                frame_cache::decode_cached_record(message, signal, r)
                            } else {
                                let dl = r.data_len.min(r.dlc as usize);
                                decode_signal_bytes_opt(signal, r.dlc, &r.payload[..dl])
                                    .ok()
                                    .flatten()
                                    .filter(|v| v.is_finite())
                            };
                            if let Some(v) = v_opt {
                                if nb_len < 5 {
                                    nb[nb_len] = v;
                                    nb_len += 1;
                                }
                            }
                        }
                        if nb_len >= 3 {
                            let med = median_small(&mut nb[..nb_len]);
                            if (value - med).abs() > threshold {
                                continue;
                            }
                        }
                    }
                }
            }
            anchors[sig_idx] = Some((display_t, value));
            remaining -= 1;
        }
        if remaining == 0 {
            break;
        }
    }
    anchors
}

#[allow(dead_code)]
pub(super) fn exact_range_multi(
    signal_levels: &[&[Level]],
    file: &File,
    message: &CachedMessageMeta,
    signals: &[Arc<SignalPlan>],
    start: u64,
    end: u64,
    diag: &mut ViewDiag,
) -> Vec<BucketAgg> {
    exact_range_multi_filtered(signal_levels, file, message, signals, &[], start, end, diag)
}

#[allow(clippy::too_many_arguments)]
pub(super) fn exact_range_multi_filtered(
    signal_levels: &[&[Level]],
    file: &File,
    message: &CachedMessageMeta,
    signals: &[Arc<SignalPlan>],
    filters: &[Option<OutlierFilter>],
    start: u64,
    end: u64,
    diag: &mut ViewDiag,
) -> Vec<BucketAgg> {
    let mut aggs = vec![BucketAgg::empty(); signals.len()];
    let mut index = start;
    // 取所有信号共享的最短层数作为对齐尝试基准（同报文所有信号层数相同，防御性取最小）。
    let shared_levels = signal_levels.iter().map(|lv| lv.len()).min().unwrap_or(0);
    let any_spike = filters
        .iter()
        .any(|f| f.as_ref().is_some_and(OutlierFilter::is_spike));

    while index <= end {
        let mut consumed = false;
        if shared_levels > 0 && signal_levels.len() == signals.len() {
            for level_idx in (0..shared_levels).rev() {
                let size = signal_levels[0][level_idx].bucket_size.max(1);
                if index % size != 0 {
                    continue;
                }
                let bucket_end = index.saturating_add(size).saturating_sub(1);
                if bucket_end > end {
                    continue;
                }
                let bucket_index = (index / size) as usize;
                // 确认每个信号的该桶索引都有效，然后各自合并自己的 min/max/sum/count。
                if signal_levels
                    .iter()
                    .all(|lv| lv[level_idx].count.get(bucket_index).is_some())
                {
                    for (sig_idx, lv) in signal_levels.iter().enumerate() {
                        let level = &lv[level_idx];
                        let count = level.count[bucket_index];
                        if count == 0 {
                            continue;
                        }
                        let min = level
                            .min
                            .get(bucket_index)
                            .copied()
                            .unwrap_or(f32::INFINITY);
                        let max = level
                            .max
                            .get(bucket_index)
                            .copied()
                            .unwrap_or(f32::NEG_INFINITY);
                        let sum = level.sum.get(bucket_index).copied().unwrap_or(0.0);
                        aggs[sig_idx].merge(min, max, sum, count as u64);
                    }
                    index = index.saturating_add(size);
                    consumed = true;
                    break;
                }
            }
        }
        if consumed {
            continue;
        }
        // 原始帧兜底：把连续的未对齐区间合并为一次批量 `read_at`，大幅降低系统调用开销。
        let base_size = if shared_levels > 0 && signal_levels.len() == signals.len() {
            signal_levels[0][0].bucket_size.max(1)
        } else {
            1
        };
        let next_aligned = if base_size > 1 && index % base_size != 0 {
            ((index / base_size) + 1).saturating_mul(base_size)
        } else {
            end.saturating_add(1)
        };
        let span_end_excl = end.saturating_add(1).min(next_aligned);
        let pad: u64 = if any_spike { 2 } else { 0 };
        let read_start = index.saturating_sub(pad);
        let read_end_excl = span_end_excl.saturating_add(pad).min(message.frames);
        let read_count = (read_end_excl.saturating_sub(read_start)) as usize;
        let path = Path::new(&message.file);
        match frame_cache::read_records_range_file(file, message, read_start, read_count, path) {
            Ok(records) => {
                if any_spike {
                    let mut spike_rings: Vec<Option<SpikeRing>> = signals
                        .iter()
                        .enumerate()
                        .map(|(i, _)| match filters.get(i).and_then(|f| f.as_ref()) {
                            Some(OutlierFilter::Spike { threshold }) => {
                                Some(SpikeRing::new(*threshold))
                            }
                            _ => None,
                        })
                        .collect();
                    for (offset, record) in records.iter().enumerate() {
                        let rec_idx = read_start + offset as u64;
                        let in_target = rec_idx >= index && rec_idx < span_end_excl;
                        for (signal_index, signal) in signals.iter().enumerate() {
                            let decoded = if message.stride as usize == frame_cache::SCALAR_F64_STRIDE
                            {
                                frame_cache::decode_cached_record(message, signal, record)
                            } else {
                                let data_len = record.data_len.min(record.dlc as usize);
                                match decode_signal_bytes_opt(
                                    signal,
                                    record.dlc,
                                    &record.payload[..data_len],
                                ) {
                                    Ok(Some(value)) if value.is_finite() => Some(value),
                                    Ok(_) => None,
                                    Err(err) => {
                                        if in_target {
                                            diag.record(format!(
                                                "解码 Ch{}/{} 失败：{}（{}）",
                                                message.channel,
                                                signal.name,
                                                err.message,
                                                message.file
                                            ));
                                        }
                                        None
                                    }
                                }
                            };
                            let Some(value) = decoded else {
                                continue;
                            };
                            if let Some(ring) = spike_rings[signal_index].as_mut() {
                                ring.push(rec_idx, value, |fidx, v, keep| {
                                    if keep && fidx >= index && fidx < span_end_excl {
                                        if let Some(agg) = aggs.get_mut(signal_index) {
                                            agg.merge(
                                                f32_min_cover(v),
                                                f32_max_cover(v),
                                                v,
                                                1,
                                            );
                                        }
                                    }
                                });
                            } else if in_target {
                                let keep = filters
                                    .get(signal_index)
                                    .and_then(|f| f.as_ref())
                                    .map_or(true, |f| f.accept_point(value));
                                if keep {
                                    if let Some(agg) = aggs.get_mut(signal_index) {
                                        agg.merge(
                                            f32_min_cover(value),
                                            f32_max_cover(value),
                                            value,
                                            1,
                                        );
                                    }
                                }
                            }
                        }
                    }
                    for (signal_index, ring_opt) in spike_rings.iter_mut().enumerate() {
                        if let Some(ring) = ring_opt.as_mut() {
                            ring.finish(|fidx, v, keep| {
                                if keep && fidx >= index && fidx < span_end_excl {
                                    if let Some(agg) = aggs.get_mut(signal_index) {
                                        agg.merge(f32_min_cover(v), f32_max_cover(v), v, 1);
                                    }
                                }
                            });
                        }
                    }
                } else {
                    for record in records {
                        for (signal_index, signal) in signals.iter().enumerate() {
                            let flt = filters.get(signal_index).and_then(|f| f.as_ref());
                            if message.stride as usize == frame_cache::SCALAR_F64_STRIDE {
                                if let Some(value) =
                                    frame_cache::decode_cached_record(message, signal, &record)
                                {
                                    if flt.map_or(true, |f| f.accept_point(value)) {
                                        if let Some(agg) = aggs.get_mut(signal_index) {
                                            agg.merge(
                                                f32_min_cover(value),
                                                f32_max_cover(value),
                                                value,
                                                1,
                                            );
                                        }
                                    }
                                }
                            } else {
                                let data_len = record.data_len.min(record.dlc as usize);
                                match decode_signal_bytes_opt(
                                    signal,
                                    record.dlc,
                                    &record.payload[..data_len],
                                ) {
                                    // A5：与金字塔构建同一个谓词过滤非有限值；多路复用未激活分支返回 Ok(None) 静默跳过。
                                    Ok(Some(value)) if value.is_finite() => {
                                        if flt.map_or(true, |f| f.accept_point(value)) {
                                            if let Some(agg) = aggs.get_mut(signal_index) {
                                                agg.merge(
                                                    f32_min_cover(value),
                                                    f32_max_cover(value),
                                                    value,
                                                    1,
                                                );
                                            }
                                        }
                                    }
                                    Ok(_) => {}
                                    Err(err) => diag.record(format!(
                                        "解码 Ch{}/{} 失败：{}（{}）",
                                        message.channel, signal.name, err.message, message.file
                                    )),
                                }
                            }
                        }
                    }
                }
            }
            Err(err) => diag.record(format!("{}（{}）", err.message, message.file)),
        }
        index = span_end_excl;
    }
    aggs
}

pub(super) fn lower_bound_time_in(
    file: &File,
    stride: usize,
    mut lo: u64,
    mut hi: u64,
    target: f64,
) -> Result<u64, CoreError> {
    while lo < hi {
        let mid = lo + (hi - lo) / 2;
        let ts = frame_cache::read_timestamp_at(file, stride, mid)?;
        if ts < target {
            lo = mid + 1;
        } else {
            hi = mid;
        }
    }
    Ok(lo)
}

pub(super) fn upper_bound_time_in(
    file: &File,
    stride: usize,
    mut lo: u64,
    mut hi: u64,
    target: f64,
) -> Result<u64, CoreError> {
    while lo < hi {
        let mid = lo + (hi - lo) / 2;
        let ts = frame_cache::read_timestamp_at(file, stride, mid)?;
        if ts <= target {
            lo = mid + 1;
        } else {
            hi = mid;
        }
    }
    Ok(lo)
}

/// 计算窗口内每个像素桶的帧下标边界。
///
/// 性能优化：
/// 1. 先只做 2 次二分定位窗口总范围 `[win_lo, win_hi]`；空窗直接返回；
/// 2. 窗口帧数 `<= 8192` 时，**一次批量 `read_at` 读取窗口段字节**并在纯内存中单调双指针扫出所有桶边界
///    （将典型缩放视图的 40,000 次 `pread` 系统调用降至 3 次）；
/// 3. 大窗口下每桶把二分下界收紧为上一个桶的边界 `prev_lo` 且上界限定为 `win_hi`，显著缩减磁盘随机读。
pub(super) fn time_boundaries(
    file: &File,
    stride: usize,
    frames: u64,
    raw_t0: f64,
    raw_t1: f64,
    n_out: usize,
    coarse: Option<&CoarseTimeIndex>,
) -> Result<Vec<u64>, CoreError> {
    let mut boundaries = Vec::with_capacity(n_out.saturating_add(1));
    if frames == 0 || n_out == 0 {
        boundaries.resize(n_out.saturating_add(1), 0);
        return Ok(boundaries);
    }

    let (lo0, hi0) = coarse
        .map(|c| c.narrow_lower(raw_t0, 0, frames))
        .unwrap_or((0, frames));
    let win_lo = lower_bound_time_in(file, stride, lo0, hi0, raw_t0)?;
    let (lo1, hi1) = coarse
        .map(|c| c.narrow_upper(raw_t1, win_lo, frames))
        .unwrap_or((win_lo, frames));
    let win_hi = upper_bound_time_in(file, stride, lo1, hi1, raw_t1)?;
    if win_hi <= win_lo {
        boundaries.resize(n_out.saturating_add(1), win_lo.min(frames));
        return Ok(boundaries);
    }

    let span = raw_t1 - raw_t0;
    let window_frames = win_hi - win_lo;
    const BATCH_THRESHOLD: u64 = 16384;
    if window_frames <= BATCH_THRESHOLD {
        if let Ok(ts_slice) =
            frame_cache::read_timestamps_range(file, stride, win_lo, window_frames as usize)
        {
            let mut cursor = 0usize;
            boundaries.push(win_lo);
            for bucket in 1..n_out {
                let target = raw_t0 + span * bucket as f64 / n_out as f64;
                while cursor < ts_slice.len() && ts_slice[cursor] < target {
                    cursor += 1;
                }
                boundaries.push(win_lo + cursor as u64);
            }
            boundaries.push(win_hi.min(frames));
            return Ok(boundaries);
        }
    }

    let mut cur_lo = win_lo;
    boundaries.push(win_lo);
    for bucket in 1..n_out {
        let target = raw_t0 + span * bucket as f64 / n_out as f64;
        let (b_lo, b_hi) = coarse
            .map(|c| c.narrow_lower(target, cur_lo, win_hi))
            .unwrap_or((cur_lo, win_hi));
        cur_lo = lower_bound_time_in(file, stride, b_lo, b_hi, target)?;
        boundaries.push(cur_lo);
    }
    boundaries.push(win_hi.min(frames));
    Ok(boundaries)
}

