//! 单信号异常值与毛刺过滤（区间 / MAD / 5 点滑动中值毛刺）。

use std::collections::VecDeque;
use std::fs::File;
use std::path::Path;

use crate::decoder::{decode_signal_bytes_opt, SignalPlan};
use crate::error::CoreError;
use crate::frame_cache::{self, CachedMessageMeta};

/// 单信号异常值剔除规则（持久化在 `SessionState.signal_filters`，重建金字塔 / `view()` / `stats()` / X-Y 全部生效）。
#[derive(Debug, Clone, PartialEq)]
pub(super) enum OutlierFilter {
    /// 有效数值区间 `[min, max]`（任意一侧可为 `None`），超出即剔除。
    Range { min: Option<f64>, max: Option<f64> },
    /// 统计离群（MAD / Modified Z-Score）：按全量中位数与 MAD 预计算 `[lo, hi]`。
    Mad { k: f64, lo: f64, hi: f64 },
    /// 突变毛刺（5 点局部滑动中值偏离 `|y - median_5| > threshold`）：精准剔除单/双帧毛刺，不伤真实阶跃。
    Spike { threshold: f64 },
}

impl OutlierFilter {
    #[inline]
    pub(super) fn accept_point(&self, value: f64) -> bool {
        if !value.is_finite() {
            return false;
        }
        match *self {
            Self::Range { min, max } => {
                min.map_or(true, |lo| value >= lo) && max.map_or(true, |hi| value <= hi)
            }
            Self::Mad { lo, hi, .. } => value >= lo && value <= hi,
            Self::Spike { .. } => true,
        }
    }

    #[inline]
    pub(super) fn is_spike(&self) -> bool {
        matches!(self, Self::Spike { .. })
    }

    pub(super) fn bounds_hint(&self) -> (Option<f64>, Option<f64>) {
        match *self {
            Self::Range { min, max } => (min, max),
            Self::Mad { lo, hi, .. } => (Some(lo), Some(hi)),
            Self::Spike { .. } => (None, None),
        }
    }

    pub(super) fn mode_str(&self) -> &'static str {
        match self {
            Self::Range { .. } => "range",
            Self::Mad { .. } => "mad",
            Self::Spike { .. } => "spike",
        }
    }
}

/// 计算 1..=5 个有限浮点数的精确中位数（零堆分配）。
#[inline]
pub(super) fn median_small(vals: &mut [f64]) -> f64 {
    let n = vals.len();
    for i in 1..n {
        let key = vals[i];
        let mut j = i;
        while j > 0 && vals[j - 1] > key {
            vals[j] = vals[j - 1];
            j -= 1;
        }
        vals[j] = key;
    }
    if n == 0 {
        0.0
    } else if n % 2 == 1 {
        vals[n / 2]
    } else {
        0.5 * (vals[n / 2 - 1] + vals[n / 2])
    }
}

/// O(1) 内存的 5 点滑动中值毛刺检测器（左 2 + 自身 + 右 2），
/// 精确识别首/中/尾单帧与双帧尖峰，同时完整保留真实阶跃跳变。
pub(super) struct SpikeRing {
    threshold: f64,
    buf: VecDeque<(u64, f64)>,
    emit_pos: usize,
}

impl SpikeRing {
    pub(super) fn new(threshold: f64) -> Self {
        Self {
            threshold: threshold.abs(),
            buf: VecDeque::with_capacity(6),
            emit_pos: 0,
        }
    }

    #[inline]
    fn decide_at(&self, pos: usize) -> (u64, f64, bool) {
        let (idx, val) = self.buf[pos];
        let len = self.buf.len();
        if len < 3 {
            return (idx, val, true);
        }
        let mut tmp = [0.0f64; 5];
        let count = len.min(5);
        for (slot, &(_, v)) in self.buf.iter().take(count).enumerate() {
            tmp[slot] = v;
        }
        let med = median_small(&mut tmp[..count]);
        (idx, val, (val - med).abs() <= self.threshold)
    }

    #[inline]
    pub(super) fn push<F: FnMut(u64, f64, bool)>(&mut self, frame_idx: u64, val: f64, mut on_decide: F) {
        self.buf.push_back((frame_idx, val));
        while self.buf.len() >= 3 && self.buf.len().saturating_sub(1 + self.emit_pos) >= 2 {
            let (idx, v, keep) = self.decide_at(self.emit_pos);
            on_decide(idx, v, keep);
            if self.emit_pos < 2 {
                self.emit_pos += 1;
            } else {
                self.buf.pop_front();
            }
        }
    }

    pub(super) fn finish<F: FnMut(u64, f64, bool)>(&mut self, mut on_decide: F) {
        while self.emit_pos < self.buf.len() {
            let (idx, v, keep) = self.decide_at(self.emit_pos);
            on_decide(idx, v, keep);
            self.emit_pos += 1;
            if self.emit_pos > 2 {
                self.buf.pop_front();
                self.emit_pos -= 1;
            }
        }
        self.buf.clear();
        self.emit_pos = 0;
    }
}

/// 对 `(t, v)` 时间序列就地应用异常值过滤器（用于 X-Y 视图）。
pub(super) fn filter_time_value_stream(samples: &mut Vec<(f64, f64)>, filter: Option<&OutlierFilter>) {
    let Some(flt) = filter else {
        return;
    };
    match *flt {
        OutlierFilter::Range { .. } | OutlierFilter::Mad { .. } => {
            samples.retain(|&(_, v)| flt.accept_point(v));
        }
        OutlierFilter::Spike { threshold } => {
            if samples.len() < 3 {
                return;
            }
            let mut ring = SpikeRing::new(threshold);
            let mut kept: Vec<(f64, f64)> = Vec::with_capacity(samples.len());
            for (i, &(_, v)) in samples.iter().enumerate() {
                ring.push(i as u64, v, |idx, val, keep| {
                    if keep {
                        kept.push((samples[idx as usize].0, val));
                    }
                });
            }
            ring.finish(|idx, val, keep| {
                if keep {
                    kept.push((samples[idx as usize].0, val));
                }
            });
            *samples = kept;
        }
    }
}

/// 均匀采样估算单个信号的鲁棒统计边界 `[median - k*sigma, median + k*sigma]`（O(1) 内存，≤65536 样本）。
pub(super) fn compute_mad_bounds(
    dir: &Path,
    message: &CachedMessageMeta,
    signal: &SignalPlan,
    k: f64,
) -> Result<(f64, f64), CoreError> {
    const MAX_SAMPLES: u64 = 65_536;
    if message.frames == 0 {
        return Ok((f64::NEG_INFINITY, f64::INFINITY));
    }
    let path = message.path(dir);
    let file = File::open(&path).map_err(|err| {
        CoreError::blf_parse(format!("打开帧缓存失败：{}（{err}）", path.display()))
    })?;
    let step = message.frames.div_ceil(MAX_SAMPLES).max(1);
    let est_cap = (message.frames / step).min(MAX_SAMPLES) as usize;
    let mut samples: Vec<f64> = Vec::with_capacity(est_cap);

    if step == 1 {
        use std::io::Read;
        let mut reader = std::io::BufReader::with_capacity(256 * 1024, file);
        let stride = message.stride as usize;
        let mut buf = [0u8; frame_cache::FD_STRIDE];
        let payload_cap = if stride == frame_cache::FD_STRIDE { 64 } else { 8 };
        for _ in 0..message.frames {
            let Some(rec) = buf.get_mut(..stride) else {
                break;
            };
            if reader.read_exact(rec).is_err() {
                break;
            }
            if stride == frame_cache::SCALAR_F64_STRIDE {
                let v = f64::from_le_bytes(rec[8..16].try_into().unwrap());
                if v.is_finite() {
                    samples.push(v);
                }
            } else {
                let dlc = rec.get(8).copied().unwrap_or(0);
                let payload = &rec[9..(9 + payload_cap).min(rec.len())];
                if let Ok(Some(v)) = decode_signal_bytes_opt(signal, dlc, payload) {
                    if v.is_finite() {
                        samples.push(v);
                    }
                }
            }
        }
    } else {
        let mut idx = 0u64;
        let path_ref = Path::new(&message.file);
        while idx < message.frames {
            if let Ok(rec) = frame_cache::read_record_at_file(&file, message, idx, path_ref) {
                if message.stride as usize == frame_cache::SCALAR_F64_STRIDE {
                    if let Some(v) = frame_cache::decode_cached_record(message, signal, &rec) {
                        if v.is_finite() {
                            samples.push(v);
                        }
                    }
                } else {
                    let data_len = rec.data_len.min(rec.dlc as usize);
                    if let Ok(Some(v)) =
                        decode_signal_bytes_opt(signal, rec.dlc, &rec.payload[..data_len])
                    {
                        if v.is_finite() {
                            samples.push(v);
                        }
                    }
                }
            }
            idx = idx.saturating_add(step);
        }
    }

    let n = samples.len();
    if n < 3 {
        return Ok((f64::NEG_INFINITY, f64::INFINITY));
    }
    samples.sort_unstable_by(f64::total_cmp);
    let median = if n % 2 == 1 {
        samples[n / 2]
    } else {
        0.5 * (samples[n / 2 - 1] + samples[n / 2])
    };
    let mut devs: Vec<f64> = samples.iter().map(|&x| (x - median).abs()).collect();
    devs.sort_unstable_by(f64::total_cmp);
    let mad = if n % 2 == 1 {
        devs[n / 2]
    } else {
        0.5 * (devs[n / 2 - 1] + devs[n / 2])
    };
    let mut sigma = 1.4826 * mad;
    if sigma <= 1e-12 {
        // MAD == 0（如大部分为常值平台，其余有渐变或尖峰）：退回 IQR / 1.349
        let q25 = samples[n / 4];
        let q75 = samples[(3 * n) / 4];
        let iqr = (q75 - q25).abs();
        if iqr > 1e-12 {
            sigma = iqr / 1.3489795;
        } else {
            // 进一步退回 [P1, P99] 截尾标准差
            let trim = n / 100;
            let core = if n > 20 && trim * 2 < n {
                &samples[trim..n - trim]
            } else {
                &samples[..]
            };
            let mean = core.iter().sum::<f64>() / core.len() as f64;
            let var = core.iter().map(|&x| (x - mean).powi(2)).sum::<f64>() / core.len() as f64;
            sigma = var.sqrt();
        }
    }
    if sigma <= 1e-12 {
        // 信号几乎恒定：允许极小浮点容差，仅剔除偏离常值的异常跳变
        let tol = (median.abs() * 1e-6).max(1e-9);
        return Ok((median - tol, median + tol));
    }
    let half = k.abs() * sigma;
    Ok((median - half, median + half))
}
