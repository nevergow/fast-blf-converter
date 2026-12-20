//! Exact DBC enum readout from a bounded, immutable cache snapshot.

use std::collections::{BTreeMap, HashMap};
use std::fs::File;
use std::path::PathBuf;
use std::sync::Arc;

use super::outlier::{OutlierFilter, SpikeRing};
use super::time_axis::{from_raw_seconds, to_raw_seconds};
use super::{upper_bound_time_in, CoarseTimeIndex};
use crate::decoder::SignalPlan;
use crate::error::CoreError;
use crate::exporter::TimeFormat;
use crate::frame_cache::{self, CacheMeta, CachedMessageMeta, CachedRecord};

pub(super) const MAX_KEYS: usize = 256;
pub(super) const MAX_TIMES: usize = 8;
// The spike filter needs up to two decodable neighbours on each side. Bound
// the search even for sparse mux branches, and never guess if context is missing.
const SPIKE_RADIUS: u64 = 8;

pub(super) type EnumSamples = HashMap<String, Vec<Option<f64>>>;

pub(super) struct EnumReadout {
    dir: PathBuf,
    meta: Arc<CacheMeta>,
    format: TimeFormat,
    groups: BTreeMap<(u32, u32), MessageReadout>,
}

#[derive(Default)]
struct MessageReadout {
    coarse: Option<Arc<CoarseTimeIndex>>,
    signals: HashMap<String, EnumSignal>,
}

struct EnumSignal {
    plan: Arc<SignalPlan>,
    filter: Option<OutlierFilter>,
}

impl EnumReadout {
    pub(super) fn new(dir: PathBuf, meta: Arc<CacheMeta>, format: TimeFormat) -> Self {
        Self {
            dir,
            meta,
            format,
            groups: BTreeMap::new(),
        }
    }

    pub(super) fn add(
        &mut self,
        message: (u32, u32),
        key: String,
        plan: &Arc<SignalPlan>,
        filter: Option<&OutlierFilter>,
        coarse: Option<&Arc<CoarseTimeIndex>>,
    ) {
        if plan.enum_values.is_empty() {
            return;
        }
        let group = self
            .groups
            .entry(message)
            .or_insert_with(|| MessageReadout {
                coarse: coarse.cloned(),
                ..MessageReadout::default()
            });
        group.signals.entry(key).or_insert_with(|| EnumSignal {
            plan: Arc::clone(plan),
            filter: filter.cloned(),
        });
    }

    pub(super) fn samples(self, times: &[f64]) -> Result<EnumSamples, CoreError> {
        let raw_min = if self.meta.t_min.is_finite() {
            self.meta.t_min
        } else {
            0.0
        };
        let targets: Vec<_> = times
            .iter()
            .map(|&t| {
                let raw = to_raw_seconds(t, raw_min, self.format);
                raw.is_finite().then(|| {
                    // Adding the origin can round up past the cursor (notably near
                    // zero on a large Unix origin). Don't expose that future frame.
                    if from_raw_seconds(raw, raw_min, self.format) > t {
                        raw.next_down()
                    } else {
                        raw
                    }
                })
            })
            .collect();
        let has_target = targets.iter().any(Option::is_some);
        let mut output = HashMap::new();
        for ((channel, frame_id), group) in self.groups {
            let Some(meta) = self
                .meta
                .message(channel, frame_id)
                .filter(|m| m.signal.is_none() && m.frames > 0)
            else {
                continue;
            };
            for key in group.signals.keys() {
                output.insert(key.clone(), vec![None; times.len()]);
            }
            if !has_target {
                continue;
            }
            let path = meta.path(&self.dir);
            let file = File::open(&path).map_err(|err| {
                CoreError::blf_open(format!("打开帧缓存失败：{}（{err}）", path.display()))
            })?;
            let stride = meta.stride as usize;
            if !matches!(stride, frame_cache::CLASSIC_STRIDE | frame_cache::FD_STRIDE) {
                return Err(CoreError::blf_parse(format!(
                    "帧缓存 stride 非法：{}",
                    path.display()
                )));
            }
            let radius = if group
                .signals
                .values()
                .any(|s| s.filter.as_ref().is_some_and(OutlierFilter::is_spike))
            {
                SPIKE_RADIUS
            } else {
                0
            };
            for (slot, raw) in targets.iter().enumerate() {
                let Some(raw) = *raw else { continue };
                let (lo, hi) = group
                    .coarse
                    .as_ref()
                    .map(|idx| idx.narrow_upper(raw, 0, meta.frames))
                    .unwrap_or((0, meta.frames));
                let end = upper_bound_time_in(&file, stride, lo, hi, raw)?;
                let Some(index) = end.checked_sub(1) else {
                    continue;
                };
                let start = index.saturating_sub(radius);
                let stop = end.saturating_add(radius).min(meta.frames);
                let records = frame_cache::read_records_range_file(
                    &file,
                    meta,
                    start,
                    (stop - start) as usize,
                    &path,
                )?;
                let center = (index - start) as usize;
                let candidate = &records[center];
                if !candidate.timestamp.is_finite() || candidate.timestamp > raw {
                    continue;
                }
                for (key, signal) in &group.signals {
                    let Some(value) =
                        frame_cache::decode_cached_record(meta, &signal.plan, candidate)
                    else {
                        continue;
                    };
                    let keep = match signal.filter.as_ref() {
                        None => true,
                        Some(OutlierFilter::Spike { threshold }) => spike_accepts(
                            meta,
                            &signal.plan,
                            &records[..center],
                            &records[center + 1..],
                            start,
                            stop,
                            value,
                            *threshold,
                        )?,
                        Some(filter) => filter.accept_point(value),
                    };
                    if keep {
                        output.get_mut(key).expect("initialized enum output")[slot] = Some(value);
                    }
                }
            }
        }
        Ok(output)
    }
}

#[allow(clippy::too_many_arguments)]
fn spike_accepts(
    meta: &CachedMessageMeta,
    plan: &SignalPlan,
    left: &[CachedRecord],
    right: &[CachedRecord],
    start: u64,
    stop: u64,
    value: f64,
    threshold: f64,
) -> Result<bool, CoreError> {
    let decode = |record: &CachedRecord| frame_cache::decode_cached_record(meta, plan, record);
    let before: Vec<_> = left.iter().rev().filter_map(decode).take(2).collect();
    let after: Vec<_> = right.iter().filter_map(decode).take(2).collect();
    if (before.len() < 2 && start != 0) || (after.len() < 2 && stop != meta.frames) {
        return Err(CoreError::bad_config(format!(
            "enum_samples: {} / {} 的毛刺检测需要超过单侧 {SPIKE_RADIUS} 帧的上下文",
            meta.file, plan.name
        )));
    }
    // Feed the same valid-sample ring used by the pyramid. Right neighbours
    // classify the candidate, but are never returned as cursor values.
    let mut ring = SpikeRing::new(threshold);
    let candidate = before.len() as u64;
    let mut kept = false;
    let mut decide = |index, _, keep| {
        if index == candidate {
            kept = keep;
        }
    };
    for (idx, v) in before
        .into_iter()
        .rev()
        .chain([value])
        .chain(after)
        .enumerate()
    {
        ring.push(idx as u64, v, &mut decide);
    }
    ring.finish(decide);
    Ok(kept)
}
