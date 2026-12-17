//! 多分辨率包络金字塔（Level / SignalPyramid / CoarseTimeIndex）与单次顺序构塔器。

use std::fs::File;
use std::path::Path;
use std::sync::Arc;

use super::outlier::{OutlierFilter, SpikeRing};
use super::SignalStats;
use crate::decoder::{decode_signal_bytes_opt, SignalPlan};
use crate::error::CoreError;
use crate::frame_cache::{self, CachedMessageMeta};

/// 金字塔的一层：四个并行数组，合计 20 字节/桶（4+4+8+4）。
#[derive(Debug, Clone)]
pub(super) struct Level {
    pub(super) bucket_size: u64,
    pub(super) min: Vec<f32>,
    pub(super) max: Vec<f32>,
    pub(super) sum: Vec<f64>,
    pub(super) count: Vec<u32>,
}

impl Level {
    pub(super) fn len(&self) -> usize {
        self.count.len()
    }

    pub(super) fn bytes(&self) -> usize {
        self.min.len() * 4 + self.max.len() * 4 + self.sum.len() * 8 + self.count.len() * 4
    }
}

/// 一个信号的多分辨率包络金字塔。
#[derive(Debug, Clone)]
pub(super) struct SignalPyramid {
    pub(super) levels: Vec<Level>,
}

impl SignalPyramid {
    pub(super) fn bytes(&self) -> usize {
        self.levels.iter().map(Level::bytes).sum()
    }
}

#[derive(Debug, Clone, Copy)]
pub(super) struct BucketAgg {
    pub(super) min: f32,
    pub(super) max: f32,
    pub(super) sum: f64,
    pub(super) count: u64,
}

impl BucketAgg {
    pub(super) fn empty() -> Self {
        Self {
            min: f32::INFINITY,
            max: f32::NEG_INFINITY,
            sum: 0.0,
            count: 0,
        }
    }

    /// 合并一个样本/桶；**拒绝** NaN/inf：
    /// 只要 min/max/sum 任一非有限就整样本跳过，`mean` 永远不会被 NaN 污染。
    pub(super) fn merge(&mut self, min: f32, max: f32, sum: f64, count: u64) {
        if count == 0 {
            return;
        }
        if !min.is_finite() || !max.is_finite() || !sum.is_finite() {
            return;
        }
        self.min = self.min.min(min);
        self.max = self.max.max(max);
        self.sum += sum;
        self.count = self.count.saturating_add(count);
    }

    pub(super) fn mean(&self) -> f64 {
        if self.count == 0 {
            0.0
        } else {
            self.sum / self.count as f64
        }
    }
}

/// 单个信号金字塔最底层的最大桶数（200,000 × 20B × 1.11 ≈ 4.4 MiB 上限）。
///
/// * 帧数 ≤ 2,000,000 时 `base_bucket_size` 保持 10（与全部既有单元测试完全一致）；
/// * 超大 4GB+ BLF（千万级帧/报文）时自动按 ×10 阶梯提升 `base_bucket_size`（100 / 1000…），
///   彻底杜绝多信号预览时金字塔内存溢出（OOM），同时由批量 `read_records_range_file` 保证缩放边界毫秒响应。
pub(super) const MAX_BASE_BUCKETS: u64 = 200_000;

/// 报文段粗粒度时间戳索引最大采样点数（4096 × 8B = 32 KiB/报文），
/// 在 `build_pyramids` 顺序读段时零额外 I/O 顺便构建，用于加速 `time_boundaries` 二分定位。
const COARSE_TIME_SAMPLES: u64 = 4096;

#[derive(Debug, Clone)]
pub(super) struct CoarseTimeIndex {
    step: u64,
    timestamps: Vec<f64>,
}

impl CoarseTimeIndex {
    /// 利用内存中的粗索引，把 `[lo, hi]`（半开区间）在磁盘二分前收紧至最多 `step` 帧宽。
    pub(super) fn narrow_lower(&self, target: f64, lo: u64, hi: u64) -> (u64, u64) {
        if self.timestamps.is_empty() || self.step == 0 || lo >= hi {
            return (lo, hi);
        }
        // 找第一个 timestamps[idx] >= target 的采样点
        let idx = self.timestamps.partition_point(|&ts| ts < target);
        let new_lo = if idx == 0 {
            lo
        } else {
            lo.max(((idx - 1) as u64).saturating_mul(self.step))
        };
        let new_hi = if idx < self.timestamps.len() {
            hi.min((idx as u64).saturating_mul(self.step).saturating_add(1))
        } else {
            hi
        };
        if new_lo <= new_hi {
            (new_lo, new_hi)
        } else {
            (lo, hi)
        }
    }

    /// 把 `upper_bound`（找第一个 `ts > target`）收紧。
    pub(super) fn narrow_upper(&self, target: f64, lo: u64, hi: u64) -> (u64, u64) {
        if self.timestamps.is_empty() || self.step == 0 || lo >= hi {
            return (lo, hi);
        }
        let idx = self.timestamps.partition_point(|&ts| ts <= target);
        let new_lo = if idx == 0 {
            lo
        } else {
            lo.max(((idx - 1) as u64).saturating_mul(self.step))
        };
        let new_hi = if idx < self.timestamps.len() {
            hi.min((idx as u64).saturating_mul(self.step).saturating_add(1))
        } else {
            hi
        };
        if new_lo <= new_hi {
            (new_lo, new_hi)
        } else {
            (lo, hi)
        }
    }
}

pub(super) struct PyramidEntry {
    pub(super) pyramid: SignalPyramid,
    pub(super) stats: SignalStats,
}


/// 金字塔包络形状用 f32；向下/向上取到最近的 f32，保证包络**覆盖**真实极值。
pub(super) fn f32_min_cover(value: f64) -> f32 {
    let rounded = value as f32;
    if (rounded as f64) <= value {
        rounded
    } else {
        f32_next_down(rounded)
    }
}

pub(super) fn f32_max_cover(value: f64) -> f32 {
    let rounded = value as f32;
    if (rounded as f64) >= value {
        rounded
    } else {
        f32_next_up(rounded)
    }
}

pub(super) fn f32_next_down(value: f32) -> f32 {
    if value.is_nan() || value == f32::NEG_INFINITY {
        return value;
    }
    if value == 0.0 {
        return -f32::from_bits(1);
    }
    let bits = value.to_bits();
    if value > 0.0 {
        f32::from_bits(bits - 1)
    } else {
        f32::from_bits(bits + 1)
    }
}

pub(super) fn f32_next_up(value: f32) -> f32 {
    if value.is_nan() || value == f32::INFINITY {
        return value;
    }
    if value == 0.0 {
        return f32::from_bits(1);
    }
    let bits = value.to_bits();
    if value > 0.0 {
        f32::from_bits(bits + 1)
    } else {
        f32::from_bits(bits - 1)
    }
}

// ---------------------------------------------------------------------------
// 选层 / 聚合
// ---------------------------------------------------------------------------

/// 选层：取**最大**（bucket 最大 = 最粗）的层，使该层在窗口内桶数 ≥ width_px；
/// 没有满足条件的层时退到最粗层（契约 §1.4 / 任务书 Step 17）。
pub(super) fn choose_level(
    pyramid: &SignalPyramid,
    i0: u64,
    i1: u64,
    width_px: usize,
) -> (usize, u64, u64, u64) {
    let width = width_px.max(1) as u64;
    let mut chosen = 0usize;
    let mut chosen_b0 = 0u64;
    let mut chosen_b1 = 0u64;
    let mut chosen_nb = 0u64;
    let mut found = false;
    for (index, level) in pyramid.levels.iter().enumerate() {
        let size = level.bucket_size.max(1);
        let b0 = i0 / size;
        let b1 = i1 / size;
        let nb = b1.saturating_sub(b0).saturating_add(1);
        if nb >= width {
            chosen = index;
            chosen_b0 = b0;
            chosen_b1 = b1;
            chosen_nb = nb;
            found = true;
        }
    }
    if !found {
        if let Some(level) = pyramid.levels.last() {
            let size = level.bucket_size.max(1);
            chosen = pyramid.levels.len().saturating_sub(1);
            chosen_b0 = i0 / size;
            chosen_b1 = i1 / size;
            chosen_nb = chosen_b1.saturating_sub(chosen_b0).saturating_add(1);
        }
    }
    (chosen, chosen_b0, chosen_b1, chosen_nb)
}

/// 精确聚合任意帧区间（同一报文的多个信号共享原始帧读取，每个信号独立读取自己的金字塔）。
///
/// 贪心用最粗的“对齐且完整”的桶；两个边界最多各剩 <10 帧才逐帧解码。
/// 读盘/解码错误写入 `diag`（A6：**不许** `Err(_) => {}` 静默吞掉）。
#[allow(dead_code)]

pub(super) struct LevelBuilder {
    pub(super) bucket_size: u64,
    pub(super) min: Vec<f32>,
    pub(super) max: Vec<f32>,
    pub(super) sum: Vec<f64>,
    pub(super) count: Vec<u32>,
}

impl LevelBuilder {
    pub(super) fn new(bucket_size: u64, buckets: usize) -> Self {
        Self {
            bucket_size,
            min: vec![f32::INFINITY; buckets],
            max: vec![f32::NEG_INFINITY; buckets],
            sum: vec![0.0; buckets],
            count: vec![0; buckets],
        }
    }

    pub(super) fn push(&mut self, frame_index: u64, value: f64) {
        // A5：金字塔构建与 view 原始帧兜底用同一个谓词过滤非有限值。
        if !value.is_finite() {
            return;
        }
        let bucket = (frame_index / self.bucket_size) as usize;
        let Some(min) = self.min.get_mut(bucket) else {
            return;
        };
        let covered_min = f32_min_cover(value);
        let covered_max = f32_max_cover(value);
        *min = min.min(covered_min);
        if let Some(max) = self.max.get_mut(bucket) {
            *max = max.max(covered_max);
        }
        if let Some(sum) = self.sum.get_mut(bucket) {
            *sum += value;
        }
        if let Some(count) = self.count.get_mut(bucket) {
            *count = count.saturating_add(1);
        }
    }

    pub(super) fn finish(self) -> Level {
        Level {
            bucket_size: self.bucket_size,
            min: self.min,
            max: self.max,
            sum: self.sum,
            count: self.count,
        }
    }
}

pub(super) fn reduce_level(previous: &Level) -> Level {
    let buckets = previous.len().div_ceil(10);
    let mut min = vec![f32::INFINITY; buckets];
    let mut max = vec![f32::NEG_INFINITY; buckets];
    let mut sum = vec![0.0f64; buckets];
    let mut count = vec![0u32; buckets];
    for index in 0..previous.len() {
        let bucket = index / 10;
        let child_count = previous.count.get(index).copied().unwrap_or(0);
        if child_count == 0 {
            continue;
        }
        if let (Some(target), Some(&source)) = (min.get_mut(bucket), previous.min.get(index)) {
            *target = target.min(source);
        }
        if let (Some(target), Some(&source)) = (max.get_mut(bucket), previous.max.get(index)) {
            *target = target.max(source);
        }
        if let (Some(target), Some(&source)) = (sum.get_mut(bucket), previous.sum.get(index)) {
            *target += source;
        }
        if let Some(target) = count.get_mut(bucket) {
            *target = target.saturating_add(child_count);
        }
    }
    Level {
        bucket_size: previous.bucket_size.saturating_mul(10),
        min,
        max,
        sum,
        count,
    }
}

#[allow(dead_code)]
pub(super) fn build_pyramids(
    dir: &Path,
    message: &CachedMessageMeta,
    signals: &[(String, Arc<SignalPlan>)],
    build_time_index: bool,
) -> Result<(Vec<(String, PyramidEntry)>, Option<CoarseTimeIndex>), CoreError> {
    build_pyramids_filtered(dir, message, signals, &[], build_time_index)
}

fn push_accepted_sample(
    entry: &mut SignalStats,
    builder: Option<&mut LevelBuilder>,
    frame_idx: u64,
    value: f64,
) {
    if entry.count == 0 {
        entry.first = value;
        entry.vmin = value;
        entry.vmax = value;
    } else {
        entry.vmin = entry.vmin.min(value);
        entry.vmax = entry.vmax.max(value);
    }
    entry.last = value;
    entry.count = entry.count.saturating_add(1);
    entry.mean += value;
    if let Some(b) = builder {
        b.push(frame_idx, value);
    }
}

pub(super) fn build_pyramids_filtered(
    dir: &Path,
    message: &CachedMessageMeta,
    signals: &[(String, Arc<SignalPlan>)],
    filters: &[Option<OutlierFilter>],
    build_time_index: bool,
) -> Result<(Vec<(String, PyramidEntry)>, Option<CoarseTimeIndex>), CoreError> {
    use std::io::Read;

    if signals.is_empty() {
        return Ok((Vec::new(), None));
    }
    let path = message.path(dir);
    let file = File::open(&path).map_err(|err| {
        CoreError::blf_parse(format!("打开帧缓存失败：{}（{err}）", path.display()))
    })?;
    let mut reader = std::io::BufReader::with_capacity(256 * 1024, file);
    let stride = message.stride as usize;

    // 自适应底层桶宽：帧数 ≤ 200 万保持 bucket_size=10；千万/亿帧按 ×10 步进，
    // 确保单信号金字塔峰值内存 ≤ ~4.4 MiB，绝不会在 4GB+ BLF 上触发 OOM。
    let mut base_bucket_size: u64 = 10;
    while message.frames.div_ceil(base_bucket_size) > MAX_BASE_BUCKETS {
        base_bucket_size = base_bucket_size.saturating_mul(10);
    }
    let base_buckets = message.frames.div_ceil(base_bucket_size) as usize;
    let mut builders: Vec<LevelBuilder> = signals
        .iter()
        .map(|_| LevelBuilder::new(base_bucket_size, base_buckets))
        .collect();
    let mut stats: Vec<SignalStats> = vec![SignalStats::default(); signals.len()];
    let mut spike_rings: Vec<Option<SpikeRing>> = signals
        .iter()
        .enumerate()
        .map(|(i, _)| match filters.get(i).and_then(|f| f.as_ref()) {
            Some(OutlierFilter::Spike { threshold }) => Some(SpikeRing::new(*threshold)),
            _ => None,
        })
        .collect();

    let coarse_step = if build_time_index && message.frames > 0 {
        message.frames.div_ceil(COARSE_TIME_SAMPLES).max(1)
    } else {
        0
    };
    let mut coarse_ts: Vec<f64> = if coarse_step > 0 {
        Vec::with_capacity(message.frames.div_ceil(coarse_step) as usize)
    } else {
        Vec::new()
    };

    let mut buffer = [0u8; frame_cache::FD_STRIDE];
    for index in 0..message.frames {
        let Some(record) = buffer.get_mut(..stride) else {
            return Err(CoreError::blf_parse("帧缓存 stride 非法"));
        };
        if let Err(err) = reader.read_exact(record) {
            return Err(CoreError::blf_parse(format!(
                "读取帧缓存失败：{}（{err}）",
                path.display()
            )));
        }
        if coarse_step > 0 && index % coarse_step == 0 {
            let ts_bytes: [u8; 8] = record[0..8].try_into().unwrap();
            coarse_ts.push(f64::from_le_bytes(ts_bytes));
        }
        if stride == frame_cache::SCALAR_F64_STRIDE {
            let val_bytes: [u8; 8] = record[8..16].try_into().unwrap();
            let value = f64::from_le_bytes(val_bytes);
            if value.is_finite() {
                for signal_index in 0..signals.len() {
                    if let Some(ring) = spike_rings[signal_index].as_mut() {
                        let entry = &mut stats[signal_index];
                        let mut builder = builders.get_mut(signal_index);
                        ring.push(index, value, |fidx, v, keep| {
                            if keep {
                                push_accepted_sample(
                                    entry,
                                    builder.as_deref_mut(),
                                    fidx,
                                    v,
                                );
                            } else {
                                entry.filtered_count = entry.filtered_count.saturating_add(1);
                            }
                        });
                    } else {
                        let keep = filters
                            .get(signal_index)
                            .and_then(|f| f.as_ref())
                            .map_or(true, |f| f.accept_point(value));
                        if keep {
                            push_accepted_sample(
                                &mut stats[signal_index],
                                builders.get_mut(signal_index),
                                index,
                                value,
                            );
                        } else {
                            stats[signal_index].filtered_count =
                                stats[signal_index].filtered_count.saturating_add(1);
                        }
                    }
                }
            }
            continue;
        }
        let dlc = record.get(8).copied().unwrap_or(0);
        let data_len = if stride == frame_cache::FD_STRIDE {
            64
        } else {
            8
        };
        let payload_start = 9.min(record.len());
        let payload_end = (payload_start + data_len).min(record.len());
        let payload = record.get(payload_start..payload_end).unwrap_or(&[]);
        for (signal_index, (_, signal)) in signals.iter().enumerate() {
            let Ok(Some(value)) = decode_signal_bytes_opt(signal, dlc, payload) else {
                continue;
            };
            if !value.is_finite() {
                continue;
            }
            if let Some(ring) = spike_rings[signal_index].as_mut() {
                let entry = &mut stats[signal_index];
                let mut builder = builders.get_mut(signal_index);
                ring.push(index, value, |fidx, v, keep| {
                    if keep {
                        push_accepted_sample(entry, builder.as_deref_mut(), fidx, v);
                    } else {
                        entry.filtered_count = entry.filtered_count.saturating_add(1);
                    }
                });
            } else {
                let keep = filters
                    .get(signal_index)
                    .and_then(|f| f.as_ref())
                    .map_or(true, |f| f.accept_point(value));
                if keep {
                    push_accepted_sample(
                        &mut stats[signal_index],
                        builders.get_mut(signal_index),
                        index,
                        value,
                    );
                } else {
                    stats[signal_index].filtered_count =
                        stats[signal_index].filtered_count.saturating_add(1);
                }
            }
        }
    }

    // 刷出所有 SpikeRing 尾部缓冲（≤4 帧）
    for (signal_index, ring_opt) in spike_rings.iter_mut().enumerate() {
        if let Some(ring) = ring_opt.as_mut() {
            let entry = &mut stats[signal_index];
            let mut builder = builders.get_mut(signal_index);
            ring.finish(|fidx, v, keep| {
                if keep {
                    push_accepted_sample(entry, builder.as_deref_mut(), fidx, v);
                } else {
                    entry.filtered_count = entry.filtered_count.saturating_add(1);
                }
            });
        }
    }

    let mut output = Vec::with_capacity(signals.len());
    let mut builder_iter = builders.into_iter();
    for (signal_index, (key, _)) in signals.iter().enumerate() {
        let mut levels = Vec::new();
        let first = match builder_iter.next() {
            Some(builder) => builder.finish(),
            None => LevelBuilder::new(base_bucket_size, 0).finish(),
        };
        levels.push(first);
        loop {
            let over = levels.last().map(|level| level.len() > 64).unwrap_or(false);
            if !over {
                break;
            }
            let next = match levels.last() {
                Some(previous) => reduce_level(previous),
                None => break,
            };
            levels.push(next);
        }
        let mut entry = stats.get(signal_index).copied().unwrap_or_default();
        if entry.count > 0 {
            entry.mean /= entry.count as f64;
        }
        output.push((
            key.clone(),
            PyramidEntry {
                pyramid: SignalPyramid { levels },
                stats: entry,
            },
        ));
    }
    let coarse_index = if coarse_step > 0 {
        Some(CoarseTimeIndex {
            step: coarse_step,
            timestamps: coarse_ts,
        })
    } else {
        None
    };
    Ok((output, coarse_index))
}

