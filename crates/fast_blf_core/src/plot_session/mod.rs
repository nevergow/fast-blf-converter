//! Step 17：`PlotSession` —— 预览的唯一数据通道（契约 `docs/INTERFACE.md` §1.4）。
//!
//! 设计要点：
//! * `open` 只做一次「扫描 → 预算 → 落盘帧缓存」；之后任何窗口都走磁盘缓存；
//! * 每个信号在其报文缓存段上按需构建多分辨率包络金字塔（10/100/1000… 帧一桶），
//!   `view()` 只读少量桶 + 二分时间戳，绝不整段读入、绝不逐帧解码整个窗口；
//! * `add_signals` 对已缓存报文立即构建金字塔；未缓存报文进入后台增量预取，
//!   已可用信号照常绘制；
//! * `set_time_format` 只改一个枚举，零解码、零 I/O。

use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};
use std::fs::File;
use std::panic::{catch_unwind, AssertUnwindSafe};
use std::path::PathBuf;
#[cfg(test)]
use std::path::Path;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};
use rayon::prelude::*;

use crate::computed;
use crate::decoder::{
    DecodePlan, MessagePlan, Progress, Selection, SignalPlan,
};
use crate::error::{CoreError, EMPTY_RESULT};
use crate::exporter::TimeFormat;
use crate::frame_cache::{self, CacheMeta, CacheOptions, CachedMessageMeta};


mod outlier;
mod analysis;
mod v2_ops;
mod v2_analysis;
mod v2_export;
pub(crate) mod v2_external;
mod v2_external_merge;
mod perf_timing;
use perf_timing::PerfTiming;
mod viewport;
use viewport::includes_key;
use outlier::{compute_mad_bounds, filter_time_value_stream, OutlierFilter};
mod time_axis;
use time_axis::{axis_to_pylist, to_raw_seconds, AxisTick, TimeInfo};
mod enum_readout;
pub(crate) mod signal_keys;
mod html_export;
use html_export::{render_html, write_html_report};
mod xy;
use xy::{
    align_and_decimate_xy, read_multi_signal_window_samples, read_signal_window_samples, XyData,
    XySeriesItem,
};
mod computed_query;
use computed_query::{
    build_computed_pyramid_and_stats, compute_slice_stats, query_computed_view,
    read_all_signal_samples_multi, read_all_signal_samples_single, read_computed_window_samples,
    ComputedSignalData,
};
mod pyramid;
#[cfg(test)]
use pyramid::build_pyramids;
use pyramid::{
    build_pyramids_filtered, choose_level, f32_max_cover, f32_min_cover, reduce_level, BucketAgg,
    CoarseTimeIndex, Level, LevelBuilder, PyramidEntry, SignalPyramid,
};
mod range_query;
#[cfg(test)]
use range_query::exact_range_multi;
use range_query::{
    decode_neighbor_anchors, exact_range_multi_filtered, lower_bound_time_in, time_boundaries,
    upper_bound_time_in,
};
/// 包络金字塔常驻内存上限（生产值）：256 MiB。
pub const PYRAMID_BUDGET_BYTES: u64 = 256 * 1024 * 1024;

/// 实际生效的预算。
///
/// 单元测试把它压到 1 MiB，否则触发淘汰需要上亿个样本；生产构建永远是
/// [`PYRAMID_BUDGET_BYTES`]（`cfg(test)` 不参与库的正常编译）。
#[cfg(test)]
pub(crate) const PYRAMID_BUDGET_LIMIT: u64 = 1024 * 1024;
#[cfg(not(test))]
pub(crate) const PYRAMID_BUDGET_LIMIT: u64 = PYRAMID_BUDGET_BYTES;

const MIB: u64 = 1024 * 1024;

/// `open_plot_session` 的 Rust 侧输入（Python config 已解析成强类型）。
pub struct SessionConfig {
    pub blf_paths: Vec<PathBuf>,
    pub dbc_by_channel: BTreeMap<u32, PathBuf>,
    pub selection: Selection,
    pub time_format: TimeFormat,
    pub cache_dir: PathBuf,
    pub cache_budget_mb: u64,
}

/// 一个可绘制信号的稳定身份。
struct CatalogSignal {
    key: String,
    channel: u32,
    message: String,
    frame_id: u32,
    unit: Option<String>,
    signal: Arc<SignalPlan>,
}

/// 全量原始统计（f64；构建金字塔时缓存，`stats()` 直接返回）。
#[derive(Debug, Clone, Copy, Default)]
pub(super) struct SignalStats {
    pub(super) count: u64,
    pub(super) vmin: f64,
    pub(super) vmax: f64,
    pub(super) mean: f64,
    pub(super) first: f64,
    pub(super) last: f64,
    /// 当前异常值过滤器剔除的有限样本数（未开启过滤时为 0）。
    pub(super) filtered_count: u64,
}

#[derive(Debug, Clone, Default)]
struct PrefetchStatus {
    busy: bool,
    done: u64,
    total: u64,
    message: String,
}

struct SessionState {
    /// 不可变快照（`Arc`）：`compute_view` 只在锁内 clone 它，真正读盘全在锁外。
    meta: Arc<CacheMeta>,
    dir: PathBuf,
    cache_hit: bool,
    /// 本会话（open + 后台预取）因目录上限 LRU 删除的其它 key 字节数。
    evicted_bytes: u64,
    active: BTreeSet<String>,
    pyramids: HashMap<String, Arc<PyramidEntry>>,
    /// 报文级粗时间戳索引（≤ 32 KiB/报文），加速 `view()` 二分定位。
    time_indices: HashMap<(u32, u32), Arc<CoarseTimeIndex>>,
    /// `pyramids` 的字节账本（与插入/淘汰一一对应，`info()` 直接读它）。
    pyramid_bytes: u64,
    /// LRU：key → 最后使用（Unix 毫秒）。
    pyramid_used: HashMap<String, u64>,
    /// 曾经建成的 key（用于区分「首次构建」与「淘汰后重建」）。
    pyramid_seen: std::collections::HashSet<String>,
    /// 累计被淘汰的信号数 / 字节数 / 重建次数（`warnings` 汇总后上报）。
    pyramid_evictions: u64,
    pyramid_evicted_bytes: u64,
    pyramid_rebuilds: u64,
    time_format: TimeFormat,
    prefetch: PrefetchStatus,
    prefetch_queue: BTreeSet<(u32, u32)>,
    /// MDF 通道组按需预取时额外请求的信号 `(frame_id, signal_name)`（如计算信号依赖的未勾选 MDF 信号）。
    prefetch_mdf_signals: HashSet<(u32, String)>,
    /// 已尝试预取过的报文（即使 BLF 中该报文 0 帧，也视为已检查，避免待求值计算信号死等）。
    prefetched_messages: HashSet<(u32, u32)>,
    warnings: Vec<String>,
    /// `view()` 真实读盘/解码错误累计数（A6：不许静默）。
    view_errors: u64,
    /// 首次读盘/解码错误的描述（含段文件名）。
    view_error_first: Option<String>,
    /// 按信号配置的异常值剔除规则（`key -> OutlierFilter`）。
    signal_filters: HashMap<String, OutlierFilter>,
    /// v0.11：用户在会话内定义的计算信号（`calc/... -> ComputedSignalData`）。
    computed: HashMap<String, Arc<ComputedSignalData>>,
    /// 依赖报文正在后台增量预取中的待求值计算信号（`calc/... -> spec_json`）。
    pending_computed: BTreeMap<String, String>,
    /// Stage C：外部台架 Excel/CSV 数据源（保留未偏移原始时间戳以便 O(N) 调整 Δt）。
    external_sources: HashMap<String, v2_external::ExternalSourceState>,
    /// 基础数据（BLF/MDF 报文）的原始时间范围。外部/计算信号变化后重算会话边界时以它为
    /// 基准，避免把上次「只扩不缩」后的 `meta.t_min/t_max` 当成基准导致旧边界残留。
    base_times: Option<(f64, f64)>,
    closed: bool,
}

impl SessionState {
    /// 从 meta 提取基础报文的时间范围；无帧时返回 None。
    fn base_times_from_meta(meta: &CacheMeta) -> Option<(f64, f64)> {
        if meta.messages.iter().any(|m| m.frames > 0)
            && meta.t_min.is_finite()
            && meta.t_max.is_finite()
        {
            Some((meta.t_min, meta.t_max))
        } else {
            None
        }
    }

    /// 记一笔金字塔占用的字节（插入/替换都走这里），随后按 LRU 预算淘汰。
    ///
    /// `protect` 是「本次 `view()` / `stats()` 正在使用的信号」，绝不淘汰。
    fn insert_pyramid(&mut self, key: String, entry: PyramidEntry, protect: &BTreeSet<String>) {
        let bytes = entry.pyramid.bytes() as u64;
        if let Some(previous) = self.pyramids.insert(key.clone(), Arc::new(entry)) {
            self.pyramid_bytes = self
                .pyramid_bytes
                .saturating_sub(previous.pyramid.bytes() as u64);
        }
        if !self.pyramid_seen.insert(key.clone()) {
            // 相同 key 已经有金字塔 → 这是淘汰后的按需重建。
            self.pyramid_rebuilds = self.pyramid_rebuilds.saturating_add(1);
        }
        self.pyramid_bytes = self.pyramid_bytes.saturating_add(bytes);
        self.pyramid_used.insert(key.clone(), now_millis());
        self.enforce_pyramid_budget(&key, protect);
    }

    /// 刷新 LRU 时间戳（信号被 `view()` / `stats()` 真正用到时调用）。
    fn touch_pyramid(&mut self, key: &str) {
        if self.pyramids.contains_key(key) {
            let now = now_millis();
            self.pyramid_used.insert(key.to_string(), now);
        }
    }

    /// 常驻金字塔字节超预算 → 按 LRU 淘汰**其它**信号。
    ///
    /// 若剩余候选全在 `protect` / `keep` 里（本次调用本身就需要它们），
    /// 宁可不淘汰 —— 正确性优先于预算，且不写告警噪音。
    fn enforce_pyramid_budget(&mut self, keep: &str, protect: &BTreeSet<String>) {
        let mut evicted = 0u64;
        let mut evicted_bytes = 0u64;
        while self.pyramid_bytes > PYRAMID_BUDGET_LIMIT {
            let victim = self
                .pyramid_used
                .iter()
                .filter(|(key, _)| key.as_str() != keep && !protect.contains(key.as_str()))
                .min_by(|a, b| a.1.cmp(b.1).then_with(|| a.0.cmp(b.0)))
                .map(|(key, _)| key.clone());
            let Some(victim) = victim else {
                break;
            };
            if let Some(entry) = self.pyramids.remove(&victim) {
                let bytes = entry.pyramid.bytes() as u64;
                self.pyramid_bytes = self.pyramid_bytes.saturating_sub(bytes);
                evicted = evicted.saturating_add(1);
                evicted_bytes = evicted_bytes.saturating_add(bytes);
            }
            self.pyramid_used.remove(&victim);
        }
        if evicted > 0 {
            self.pyramid_evictions = self.pyramid_evictions.saturating_add(evicted);
            self.pyramid_evicted_bytes = self
                .pyramid_evicted_bytes
                .saturating_add(evicted_bytes);
        }
    }
}

struct SessionInner {
    state: Mutex<SessionState>,
    cache_dir: PathBuf,
    key: String,
    blf_paths: Vec<PathBuf>,
    dbc_by_channel: BTreeMap<u32, PathBuf>,
    budget_mb: u64,
    catalog: Vec<CatalogSignal>,
    catalog_by_key: HashMap<String, usize>,
    messages: BTreeMap<(u32, u32), Arc<MessagePlan>>,
    /// `.inuse-<pid>-<nonce>` 租约文件；`close`/`Drop` 时尽力删。
    lease: Mutex<Option<PathBuf>>,
    /// `last_used_at` 刷新节流（Unix 毫秒）。
    last_touch_millis: AtomicU64,
    /// 后台预取已扫字节与总字节（无锁原子更新，供 `prefetch_status()` 展示真实百分比）。
    prefetch_bytes_done: AtomicU64,
    prefetch_bytes_total: AtomicU64,
}

impl SessionInner {
    fn cache_options(&self) -> CacheOptions<'_> {
        CacheOptions {
            blf_paths: &self.blf_paths,
            dbc_by_channel: &self.dbc_by_channel,
            cache_dir: &self.cache_dir,
            budget_mb: self.budget_mb,
        }
    }

    fn lock_state(&self) -> std::sync::MutexGuard<'_, SessionState> {
        self.state
            .lock()
            .unwrap_or_else(|poison| poison.into_inner())
    }

    fn lock_lease(&self) -> std::sync::MutexGuard<'_, Option<PathBuf>> {
        self.lease
            .lock()
            .unwrap_or_else(|poison| poison.into_inner())
    }

    /// `close()` 的实体：纯内存状态 + 删一个租约文件，**不做任何长 I/O**。
    ///
    /// 预取线程在每个进度检查点（≈ 50 ms）看 `closed`，因此它会在下一次检查点退出。
    fn close_impl(&self) {
        {
            let mut state = self.lock_state();
            state.closed = true;
            state.active.clear();
            state.pyramids.clear();
            state.time_indices.clear();
            state.pyramid_bytes = 0;
            state.pyramid_used.clear();
            state.pyramid_seen.clear();
            state.prefetch_queue.clear();
            state.prefetch.busy = false;
            state.prefetch.message = "已关闭会话".to_string();
        }
        let lease = self.lock_lease().take();
        if let Some(path) = lease {
            frame_cache::release_lease(&path);
        }
    }

    /// 锁内只取内存快照（供 `info()`），锁全部在 `py.detach` 内取。
    fn info_snapshot(&self) -> InfoSnapshot {
        let state = self.lock_state();
        let mut warnings = state.warnings.clone();
        if let Some(first) = &state.view_error_first {
            warnings.push(format!(
                "视图读取共 {} 个错误（首次：{}）",
                state.view_errors, first
            ));
        }
        // B2：金字塔淘汰 / 重建都必须上报（正常命中时一条都不多）。
        if state.pyramid_evictions > 0 || state.pyramid_rebuilds > 0 {
            warnings.push(format!(
                "包络金字塔超 {} MiB 上限：LRU 已淘汰 {} 个信号（共 {} 字节），已按需重建 {} 次",
                PYRAMID_BUDGET_LIMIT / MIB,
                state.pyramid_evictions,
                state.pyramid_evicted_bytes,
                state.pyramid_rebuilds
            ));
        }
        InfoSnapshot {
            time_info: TimeInfo::from_meta(&state.meta, state.time_format),
            files: state
                .meta
                .files
                .iter()
                .map(|file| file.path.clone())
                .collect(),
            cache_bytes: state.meta.cache_bytes,
            cache_hit: state.cache_hit,
            evicted_bytes: state.evicted_bytes,
            warnings,
            message_set: state
                .meta
                .messages
                .iter()
                .filter(|message| message.signal.is_none())
                .map(|message| (message.channel, message.frame_id))
                .collect(),
            cached_signals: state
                .meta
                .messages
                .iter()
                .filter_map(|message| {
                    message
                        .signal
                        .as_ref()
                        .map(|sig| (message.channel, message.frame_id, sig.clone()))
                })
                .collect(),
            pyramid_bytes: state.pyramid_bytes,
            pyramid_budget_bytes: PYRAMID_BUDGET_LIMIT,
            prefetch_busy: state.prefetch.busy,
            computed: state.computed.values().cloned().collect(),
        }
    }

    /// 金字塔「按需重建」入口：把 active 里**已缓存、但金字塔被 LRU 淘汰**的信号补回来。
    ///
    /// * 只重建 `meta` 里已有报文段的信号（未缓存报文仍走预取，`view()` 记为 pending）；
    /// * 失败只记 warning，不把 `view()` 变成异常（与预取路径一致）；
    /// * 本次调用重建的全部信号都受保护，不会被自己这次插入挤掉。
    fn ensure_active_pyramids(&self, keys: Option<&BTreeSet<String>>) {
        let jobs: BTreeMap<(u32, u32), Vec<String>> = {
            let state = self.lock_state();
            if state.closed {
                return;
            }
            let mut jobs: BTreeMap<(u32, u32), Vec<String>> = BTreeMap::new();
            for key in &state.active {
                if !includes_key(keys, key) || state.pyramids.contains_key(key) {
                    continue;
                }
                let Some(&index) = self.catalog_by_key.get(key) else {
                    continue;
                };
                let catalog = &self.catalog[index];
                if !state
                    .meta
                    .has_signal(catalog.channel, catalog.frame_id, &catalog.signal.name)
                {
                    continue;
                }
                jobs.entry((catalog.channel, catalog.frame_id))
                    .or_default()
                    .push(key.clone());
            }
            jobs
        };
        if jobs.is_empty() {
            return;
        }
        let protect: BTreeSet<String> = jobs.values().flatten().cloned().collect();
        for (message_key, wanted) in jobs {
            match self.build_for_message(message_key, &wanted) {
                Ok((built, time_index)) => {
                    let mut state = self.lock_state();
                    if state.closed {
                        return;
                    }
                    if let Some(idx) = time_index {
                        state.time_indices.insert(message_key, Arc::new(idx));
                    }
                    for (key, entry) in built {
                        state.insert_pyramid(key, entry, &protect);
                    }
                }
                Err(err) => {
                    let mut state = self.lock_state();
                    state
                        .warnings
                        .push(format!("重建包络金字塔失败：{}", err.message));
                }
            }
        }
    }

    /// 节流刷新 `meta.last_used_at`（≤ 60 s 一次）；抢不到 key 锁就放弃，绝不阻塞 `view`。
    fn touch_if_due(&self) {
        let now = now_millis();
        let previous = self.last_touch_millis.load(Ordering::Relaxed);
        if now.saturating_sub(previous) < frame_cache::TOUCH_INTERVAL_MILLIS {
            return;
        }
        if self
            .last_touch_millis
            .compare_exchange(previous, now, Ordering::Relaxed, Ordering::Relaxed)
            .is_err()
        {
            return;
        }
        let _ = frame_cache::touch_meta(
            &self.cache_dir,
            &self.key,
            Duration::from_millis(150),
        );
    }

    /// 记录 `view()` 期间的真实错误（锁内只改两个字段，无 I/O）。
    fn record_view_errors(&self, diag: &ViewDiag) {
        if diag.errors == 0 {
            return;
        }
        let mut state = self.lock_state();
        state.view_errors = state.view_errors.saturating_add(diag.errors);
        if state.view_error_first.is_none() {
            state.view_error_first = diag.first.clone();
        }
    }

    fn build_for_message(
        &self,
        message_key: (u32, u32),
        wanted: &[String],
    ) -> Result<(Vec<(String, PyramidEntry)>, Option<CoarseTimeIndex>), CoreError> {
        if message_key.0 == crate::mdf3::MDF_VIRTUAL_CHANNEL {
            let mut per_sig_jobs: Vec<(
                CachedMessageMeta,
                PathBuf,
                String,
                Arc<SignalPlan>,
                Option<OutlierFilter>,
            )> = Vec::new();
            {
                let state = self.lock_state();
                let dir = state.dir.clone();
                for key in wanted {
                    if let Some(&index) = self.catalog_by_key.get(key) {
                        let sig = Arc::clone(&self.catalog[index].signal);
                        if let Some(seg) = state
                            .meta
                            .segment_for_signal(message_key.0, message_key.1, &sig.name)
                            .cloned()
                        {
                            let flt = state.signal_filters.get(key).cloned();
                            per_sig_jobs.push((seg, dir.clone(), key.clone(), sig, flt));
                        }
                    }
                }
            }
            let mut all_built = Vec::with_capacity(per_sig_jobs.len());
            for (seg_meta, dir, key, sig, flt) in per_sig_jobs {
                let (built, _) =
                    build_pyramids_filtered(&dir, &seg_meta, &[(key, sig)], &[flt], false)?;
                all_built.extend(built);
            }
            return Ok((all_built, None));
        }

        let state = self.lock_state();
        let Some(message_meta) = state.meta.message(message_key.0, message_key.1).cloned() else {
            return Ok((Vec::new(), None));
        };
        let dir = state.dir.clone();
        let need_time_index = !state.time_indices.contains_key(&message_key);
        let mut signals: Vec<(String, Arc<SignalPlan>)> = Vec::with_capacity(wanted.len());
        let mut filters: Vec<Option<OutlierFilter>> = Vec::with_capacity(wanted.len());
        for key in wanted {
            if let Some(&index) = self.catalog_by_key.get(key) {
                signals.push((key.clone(), Arc::clone(&self.catalog[index].signal)));
                filters.push(state.signal_filters.get(key).cloned());
            }
        }
        drop(state);

        build_pyramids_filtered(&dir, &message_meta, &signals, &filters, need_time_index)
    }

    /// 计算一个窗口的抽稀包络。
    ///
    /// **锁粒度**：锁内只拿一份快照（`Arc<CacheMeta>` + 金字塔句柄 + 时间参数），
    /// 立即放锁；所有 `read_at` / 解码都在锁外进行。因此预取线程持锁时，
    /// `view()` 不会把锁竞争带回到持有 GIL 的 UI 线程上。
    fn compute_view(&self, t0: f64, t1: f64, width_px: usize) -> Result<ViewData, CoreError> {
        self.compute_view_measured(t0, t1, width_px, None, None)
    }

    fn compute_view_measured(
        &self,
        t0: f64,
        t1: f64,
        width_px: usize,
        keys: Option<&BTreeSet<String>>,
        mut timing: Option<&mut PerfTiming>,
    ) -> Result<ViewData, CoreError> {
        // B2：金字塔被 LRU 淘汰后，在本次 view 前按需重建（只重建已缓存报文）。
        self.ensure_active_pyramids(keys);
        let snapshot = self.view_snapshot(keys);
        let time_info = snapshot.time_info.clone();
        if snapshot.closed || width_px == 0 {
            return Ok(ViewData {
                t: Vec::new(),
                series: Vec::new(),
                truncated: width_px == 0,
                t_min_str: time_info.t_min_str,
                t_max_str: time_info.t_max_str,
                t_axis: time_info.t_axis,
            });
        }
        let (t0, t1) = if t0 <= t1 { (t0, t1) } else { (t1, t0) };
        if !t0.is_finite() || !t1.is_finite() || t1 <= t0 {
            return Ok(ViewData {
                t: Vec::new(),
                series: Vec::new(),
                truncated: true,
                t_min_str: time_info.t_min_str,
                t_max_str: time_info.t_max_str,
                t_axis: time_info.t_axis,
            });
        }
        if let Some(measurement) = timing.as_deref_mut() {
            measurement.begin_query();
        }
        // 上限保护：GUI 实际只用 ≤2000，但接口允许调用方传更大值。
        let n_out = width_px.clamp(1, 100_000);
        let meta = Arc::clone(&snapshot.meta);
        let format = snapshot.format;
        let raw_min = if meta.t_min.is_finite() {
            meta.t_min
        } else {
            0.0
        };
        let raw_t0 = to_raw_seconds(t0, raw_min, format);
        let raw_t1 = to_raw_seconds(t1, raw_min, format);
        let span = t1 - t0;

        struct PendingSeries {
            key: String,
            values: Vec<Option<BucketAgg>>,
            left: Option<(f64, f64)>,
            right: Option<(f64, f64)>,
        }

        // 锁外：多报文并发打开段文件 / 二分定位 / 逐桶读盘（保持 BTreeMap 确定顺序）。
        let process_segment =
            |message_meta: &CachedMessageMeta,
             entries: &[(String, Arc<PyramidEntry>, Arc<SignalPlan>)],
             coarse_idx: Option<&CoarseTimeIndex>,
             local_pending: &mut Vec<PendingSeries>,
             local_diag: &mut ViewDiag| {
                if message_meta.frames == 0 || entries.is_empty() {
                    return;
                }
                let path = message_meta.path(&snapshot.dir);
                let file = match File::open(&path) {
                    Ok(file) => file,
                    Err(err) => {
                        local_diag.record(format!(
                            "打开帧缓存失败：{}（{err}）",
                            message_meta.file
                        ));
                        return;
                    }
                };
                let stride = message_meta.stride as usize;
                let boundaries = match time_boundaries(
                    &file,
                    stride,
                    message_meta.frames,
                    raw_t0,
                    raw_t1,
                    n_out,
                    coarse_idx,
                ) {
                    Ok(boundaries) => boundaries,
                    Err(err) => {
                        local_diag.record(format!("{}（{}）", err.message, message_meta.file));
                        return;
                    }
                };
                let first = boundaries.first().copied().unwrap_or(0);
                let last_exclusive = boundaries.last().copied().unwrap_or(0);
                let signals: Vec<Arc<SignalPlan>> = entries
                    .iter()
                    .map(|(_, _, signal)| Arc::clone(signal))
                    .collect();
                let filters: Vec<Option<OutlierFilter>> = entries
                    .iter()
                    .map(|(key, _, _)| snapshot.signal_filters.get(key).cloned())
                    .collect();

                let left_anchors = if first > 0 {
                    decode_neighbor_anchors(
                        &file,
                        message_meta,
                        &signals,
                        &filters,
                        first - 1,
                        -1,
                        raw_min,
                        format,
                        local_diag,
                    )
                } else {
                    vec![None; signals.len()]
                };
                let right_anchors = if last_exclusive < message_meta.frames {
                    decode_neighbor_anchors(
                        &file,
                        message_meta,
                        &signals,
                        &filters,
                        last_exclusive,
                        1,
                        raw_min,
                        format,
                        local_diag,
                    )
                } else {
                    vec![None; signals.len()]
                };

                if last_exclusive <= first {
                    if left_anchors.iter().all(Option::is_none)
                        && right_anchors.iter().all(Option::is_none)
                    {
                        return;
                    }
                    for (index, (key, _, _)) in entries.iter().enumerate() {
                        local_pending.push(PendingSeries {
                            key: key.clone(),
                            values: vec![None; n_out],
                            left: left_anchors.get(index).copied().flatten(),
                            right: right_anchors.get(index).copied().flatten(),
                        });
                    }
                    return;
                }
                let i0 = first;
                let i1 = last_exclusive - 1;
                let (level_index, _, _, _) =
                    choose_level(&entries[0].1.pyramid, i0, i1, width_px);
                let signal_levels: Vec<&[Level]> = entries
                    .iter()
                    .map(|(_, entry, _)| {
                        let cap = level_index.min(entry.pyramid.levels.len().saturating_sub(1));
                        entry
                            .pyramid
                            .levels
                            .get(..=cap)
                            .unwrap_or(&entry.pyramid.levels[..])
                    })
                    .collect();
                let mut values: Vec<Vec<Option<BucketAgg>>> =
                    vec![Vec::with_capacity(n_out); entries.len()];
                for bucket in 0..n_out {
                    let start = boundaries.get(bucket).copied().unwrap_or(0);
                    let next = boundaries.get(bucket + 1).copied().unwrap_or(0);
                    if next <= start {
                        for series in &mut values {
                            series.push(None);
                        }
                        continue;
                    }
                    let end = next - 1;
                    let aggs = exact_range_multi_filtered(
                        &signal_levels,
                        &file,
                        message_meta,
                        &signals,
                        &filters,
                        start,
                        end,
                        local_diag,
                    );
                    for (index, agg) in aggs.into_iter().enumerate() {
                        if let Some(series) = values.get_mut(index) {
                            series.push(if agg.count == 0 { None } else { Some(agg) });
                        }
                    }
                }
                for (index, (key, _, _)) in entries.iter().enumerate() {
                    let values = values
                        .get_mut(index)
                        .map(std::mem::take)
                        .unwrap_or_default();
                    local_pending.push(PendingSeries {
                        key: key.clone(),
                        values,
                        left: left_anchors.get(index).copied().flatten(),
                        right: right_anchors.get(index).copied().flatten(),
                    });
                }
            };

        let msg_jobs: Vec<(&(u32, u32), &Vec<(String, Arc<PyramidEntry>, Arc<SignalPlan>)>)> =
            snapshot.by_message.iter().collect();
        let process_msg =
            |&(message_key, entries): &(&(u32, u32), &Vec<(String, Arc<PyramidEntry>, Arc<SignalPlan>)>)|
             -> (Vec<PendingSeries>, ViewDiag) {
                let mut local_pending: Vec<PendingSeries> = Vec::new();
                let mut local_diag = ViewDiag::default();
                if entries.is_empty() {
                    return (local_pending, local_diag);
                }
                if message_key.0 == crate::mdf3::MDF_VIRTUAL_CHANNEL {
                    for entry in entries.iter() {
                        let Some(seg_meta) =
                            meta.segment_for_signal(message_key.0, message_key.1, &entry.2.name)
                        else {
                            continue;
                        };
                        process_segment(
                            seg_meta,
                            std::slice::from_ref(entry),
                            None,
                            &mut local_pending,
                            &mut local_diag,
                        );
                    }
                    return (local_pending, local_diag);
                }
                let Some(message_meta) = meta.message(message_key.0, message_key.1) else {
                    local_diag.record(format!(
                        "缓存 meta 缺少报文段 Ch{}/id{:#x}",
                        message_key.0, message_key.1
                    ));
                    return (local_pending, local_diag);
                };
                let coarse_idx = snapshot.time_indices.get(message_key).map(|a| a.as_ref());
                process_segment(
                    message_meta,
                    entries,
                    coarse_idx,
                    &mut local_pending,
                    &mut local_diag,
                );
                (local_pending, local_diag)
            };

        let chunk_results: Vec<(Vec<PendingSeries>, ViewDiag)> = if msg_jobs.len() > 1 {
            msg_jobs.par_iter().map(process_msg).collect()
        } else {
            msg_jobs.iter().map(process_msg).collect()
        };
        let mut pending: Vec<PendingSeries> = Vec::new();
        let mut diag = ViewDiag::default();
        for (mut lp, ld) in chunk_results {
            pending.append(&mut lp);
            if ld.errors > 0 {
                diag.errors = diag.errors.saturating_add(ld.errors);
                if diag.first.is_none() {
                    diag.first = ld.first;
                }
            }
        }
        // v0.11：合并激活的计算信号（零磁盘 I/O，基于原始样本金字塔与二分窗口）
        for comp in &snapshot.computed {
            let flt = snapshot.signal_filters.get(&comp.key);
            let (values, left, right) = query_computed_view(
                comp,
                flt,
                raw_t0,
                raw_t1,
                raw_min,
                format,
                n_out,
            );
            pending.push(PendingSeries {
                key: comp.key.clone(),
                values,
                left,
                right,
            });
        }

        let mut out_t: Vec<f64> = Vec::new();
        let mut out_series: Vec<ViewSeries> = pending
            .iter()
            .map(|series| ViewSeries {
                key: series.key.clone(),
                min: Vec::new(),
                max: Vec::new(),
                mean: Vec::new(),
                left: series.left,
                right: series.right,
                gaps: snapshot
                    .external_gaps
                    .get(&series.key)
                    .map(|gs| {
                        gs.iter()
                            .map(|&(a, b)| {
                                (
                                    time_axis::from_raw_seconds(a, raw_min, format),
                                    time_axis::from_raw_seconds(b, raw_min, format),
                                )
                            })
                            .collect()
                    })
                    .unwrap_or_default(),
            })
            .collect();
        for bucket in 0..n_out {
            let keep = pending
                .iter()
                .any(|series| series.values.get(bucket).and_then(|value| *value).is_some());
            if !keep {
                continue;
            }
            out_t.push(t0 + (bucket as f64 + 0.5) * span / n_out as f64);
            for (index, series) in pending.iter().enumerate() {
                let Some(target) = out_series.get_mut(index) else {
                    continue;
                };
                match series.values.get(bucket).and_then(|value| *value) {
                    Some(agg) => {
                        target.min.push(agg.min as f64);
                        target.max.push(agg.max as f64);
                        target.mean.push(agg.mean());
                    }
                    None => {
                        target.min.push(f64::NAN);
                        target.max.push(f64::NAN);
                        target.mean.push(f64::NAN);
                    }
                }
            }
        }

        // A7：`truncated` **只**由“真缺数据”（金字塔未就绪 / 读盘或解码出错）置位；
        // 稀疏（桶为空但数据可信）不再算 truncated。
        let truncated = snapshot.pending > 0 || diag.errors > 0;
        if let Some(measurement) = timing.as_deref_mut() {
            measurement.finish_query();
        }
        self.record_view_errors(&diag);
        self.touch_if_due();
        Ok(ViewData {
            t: out_t,
            series: out_series,
            truncated,
            t_min_str: time_info.t_min_str,
            t_max_str: time_info.t_max_str,
            t_axis: time_info.t_axis,
        })
    }

    /// 锁内取一份轻量快照：`meta` 是 `Arc`，金字塔是 `Arc`，全程零 I/O。
    fn view_snapshot(&self, keys: Option<&BTreeSet<String>>) -> ViewSnapshot {
        let mut state = self.lock_state();
        let mut by_message: BTreeMap<
            (u32, u32),
            Vec<(String, Arc<PyramidEntry>, Arc<SignalPlan>)>,
        > = BTreeMap::new();
        let mut pending = 0u64;
        let used: Vec<String> = state
            .active
            .iter()
            .filter(|key| includes_key(keys, key) && state.pyramids.contains_key(*key))
            .cloned()
            .collect();
        // 本次 view 真正用到的信号刷新 LRU 时间戳，避免“正在看的信号”被后续淘汰。
        for key in &used {
            state.touch_pyramid(key);
        }
        let mut active_computed: Vec<Arc<ComputedSignalData>> = Vec::new();
        for key in &state.active {
            if !includes_key(keys, key) {
                continue;
            }
            if let Some(comp) = state.computed.get(key) {
                active_computed.push(Arc::clone(comp));
                continue;
            }
            let Some(&index) = self.catalog_by_key.get(key) else {
                continue;
            };
            let catalog = &self.catalog[index];
            match state.pyramids.get(key) {
                Some(entry) => by_message
                    .entry((catalog.channel, catalog.frame_id))
                    .or_default()
                    .push((key.clone(), Arc::clone(entry), Arc::clone(&catalog.signal))),
                None => pending = pending.saturating_add(1),
            }
        }
        let mut time_indices: HashMap<(u32, u32), Arc<CoarseTimeIndex>> = HashMap::new();
        for msg_key in by_message.keys() {
            if let Some(idx) = state.time_indices.get(msg_key) {
                time_indices.insert(*msg_key, Arc::clone(idx));
            }
        }
        ViewSnapshot {
            closed: state.closed,
            time_info: TimeInfo::from_meta(&state.meta, state.time_format),
            dir: state.dir.clone(),
            format: state.time_format,
            meta: Arc::clone(&state.meta),
            by_message,
            computed: active_computed,
            time_indices,
            signal_filters: state.signal_filters.clone(),
            pending,
            external_gaps: state
                .external_sources
                .values()
                .filter(|src| !src.gaps.is_empty())
                .flat_map(|src| {
                    src.columns
                        .iter()
                        .map(move |c| (c.key.clone(), src.gaps.clone()))
                })
                .collect(),
        }
    }

    fn add_signals_with_arc(self: Arc<Self>, keys: &[String]) -> Result<(u64, u64), CoreError> {
        let mut added = 0u64;
        let mut pending = 0u64;
        let mut to_build: BTreeMap<(u32, u32), Vec<String>> = BTreeMap::new();
        let mut need_prefetch = false;
        {
            let mut state = self.lock_state();
            if state.closed {
                return Ok((0, 0));
            }
            for key in keys {
                if state.computed.contains_key(key) {
                    if state.active.insert(key.clone()) {
                        added += 1;
                    }
                    continue;
                }
                if state.pending_computed.contains_key(key) {
                    state.active.insert(key.clone());
                    pending += 1;
                    continue;
                }
                let Some(&catalog_index) = self.catalog_by_key.get(key) else {
                    continue;
                };
                let catalog = &self.catalog[catalog_index];
                let message_key = (catalog.channel, catalog.frame_id);
                if state.active.insert(key.clone()) {
                    added += 1;
                }
                if state
                    .meta
                    .has_signal(catalog.channel, catalog.frame_id, &catalog.signal.name)
                {
                    if !state.pyramids.contains_key(key) {
                        to_build.entry(message_key).or_default().push(key.clone());
                    }
                } else if self.messages.contains_key(&message_key) {
                    pending += 1;
                    state.prefetch_queue.insert(message_key);
                    need_prefetch = true;
                }
            }
        }

        let jobs: Vec<((u32, u32), Vec<String>)> = to_build.into_iter().collect();
        let built_batches: Vec<Result<((u32, u32), Vec<String>, Vec<(String, PyramidEntry)>, Option<CoarseTimeIndex>), CoreError>> =
            if jobs.len() > 1 {
                jobs.into_par_iter()
                    .map(|(message_key, wanted)| {
                        let (built, idx) = self.build_for_message(message_key, &wanted)?;
                        Ok((message_key, wanted, built, idx))
                    })
                    .collect()
            } else {
                jobs.into_iter()
                    .map(|(message_key, wanted)| {
                        let (built, idx) = self.build_for_message(message_key, &wanted)?;
                        Ok((message_key, wanted, built, idx))
                    })
                    .collect()
            };
        for batch_res in built_batches {
            let (message_key, wanted, built, time_index) = batch_res?;
            let protect: BTreeSet<String> = wanted.into_iter().collect();
            let mut state = self.lock_state();
            if state.closed {
                return Ok((0, 0));
            }
            if let Some(idx) = time_index {
                state.time_indices.insert(message_key, Arc::new(idx));
            }
            for (key, entry) in built {
                state.insert_pyramid(key, entry, &protect);
            }
        }

        if need_prefetch {
            start_prefetch(Arc::clone(&self));
        }
        Ok((added, pending))
    }

    /// 配置或清除单个信号的异常值剔除规则，并立即基于磁盘缓存段重建该信号金字塔与全量统计。
    fn set_signal_filter_impl(
        &self,
        key: &str,
        mode: &str,
        min_val: Option<f64>,
        max_val: Option<f64>,
        threshold: Option<f64>,
    ) -> Result<(Option<OutlierFilter>, SignalStats, bool), CoreError> {
        let computed_opt = {
            let state = self.lock_state();
            state.computed.get(key).cloned()
        };
        if let Some(comp) = computed_opt {
            let mode_norm = mode.trim().to_ascii_lowercase();
            let new_filter: Option<OutlierFilter> = match mode_norm.as_str() {
                "" | "off" | "none" => None,
                "range" => {
                    let lo = min_val.filter(|v| v.is_finite());
                    let hi = max_val.filter(|v| v.is_finite());
                    if let (Some(a), Some(b)) = (lo, hi) {
                        if a > b {
                            return Err(CoreError::bad_config(format!(
                                "异常值有效区间非法：下限 {a} 大于上限 {b}"
                            )));
                        }
                    }
                    if lo.is_none() && hi.is_none() {
                        None
                    } else {
                        Some(OutlierFilter::Range { min: lo, max: hi })
                    }
                }
                "spike" => {
                    let thr = threshold.unwrap_or(0.0);
                    if !thr.is_finite() || thr <= 0.0 {
                        return Err(CoreError::bad_config(
                            "尖峰突变阈值必须为正数（例如 10.0）",
                        ));
                    }
                    Some(OutlierFilter::Spike { threshold: thr })
                }
                "mad" => {
                    let k = threshold.unwrap_or(3.5);
                    if !k.is_finite() || k <= 0.0 {
                        return Err(CoreError::bad_config(
                            "离群统计倍数 k 必须为正数（例如 3.5）",
                        ));
                    }
                    let mut finite: Vec<f64> =
                        comp.values.iter().copied().filter(|v| v.is_finite()).collect();
                    let (lo, hi) = if finite.is_empty() {
                        (f64::NEG_INFINITY, f64::INFINITY)
                    } else {
                        finite.sort_by(f64::total_cmp);
                        let med = finite[finite.len() / 2];
                        let mut devs: Vec<f64> = finite.iter().map(|v| (v - med).abs()).collect();
                        devs.sort_by(f64::total_cmp);
                        let mad = devs[devs.len() / 2];
                        let scale = 1.4826 * mad;
                        if scale <= 1e-12 {
                            (med, med)
                        } else {
                            (med - k * scale, med + k * scale)
                        }
                    };
                    Some(OutlierFilter::Mad { k, lo, hi })
                }
                other => {
                    return Err(CoreError::bad_config(format!(
                        "不支持的异常值剔除模式：`{other}`（合法值：off / range / spike / mad）"
                    )));
                }
            };
            let mut filtered_pairs: Vec<(f64, f64)> = comp
                .times
                .iter()
                .copied()
                .zip(comp.values.iter().copied())
                .collect();
            let orig_len = filtered_pairs.len() as u64;
            filter_time_value_stream(&mut filtered_pairs, new_filter.as_ref());
            let mut stats = compute_slice_stats(
                &filtered_pairs.iter().map(|&(_, v)| v).collect::<Vec<f64>>(),
            );
            stats.filtered_count = orig_len.saturating_sub(stats.count);
            let mut state = self.lock_state();
            if state.closed {
                return Ok((None, SignalStats::default(), true));
            }
            match &new_filter {
                Some(flt) => {
                    state.signal_filters.insert(key.to_string(), flt.clone());
                }
                None => {
                    state.signal_filters.remove(key);
                }
            }
            return Ok((new_filter, stats, false));
        }

        let Some(&cat_idx) = self.catalog_by_key.get(key) else {
            return Err(CoreError::bad_config(format!(
                "未知信号 key：{key}（无法设置异常值过滤）"
            )));
        };
        let cat = &self.catalog[cat_idx];
        let msg_key = (cat.channel, cat.frame_id);

        let mode_norm = mode.trim().to_ascii_lowercase();
        let new_filter: Option<OutlierFilter> = match mode_norm.as_str() {
            "" | "off" | "none" => None,
            "range" => {
                let lo = min_val.filter(|v| v.is_finite());
                let hi = max_val.filter(|v| v.is_finite());
                if let (Some(a), Some(b)) = (lo, hi) {
                    if a > b {
                        return Err(CoreError::bad_config(format!(
                            "异常值有效区间非法：下限 {a} 大于上限 {b}"
                        )));
                    }
                }
                if lo.is_none() && hi.is_none() {
                    None
                } else {
                    Some(OutlierFilter::Range { min: lo, max: hi })
                }
            }
            "spike" => {
                let thr = threshold.unwrap_or(0.0);
                if !thr.is_finite() || thr <= 0.0 {
                    return Err(CoreError::bad_config(
                        "尖峰突变阈值必须为正数（例如 10.0）",
                    ));
                }
                Some(OutlierFilter::Spike { threshold: thr })
            }
            "mad" => {
                let k = threshold.unwrap_or(3.5);
                if !k.is_finite() || k <= 0.0 {
                    return Err(CoreError::bad_config(
                        "离群统计倍数 k 必须为正数（例如 3.5）",
                    ));
                }
                let (dir, seg_opt) = {
                    let state = self.lock_state();
                    (
                        state.dir.clone(),
                        state
                            .meta
                            .segment_for_signal(cat.channel, cat.frame_id, &cat.signal.name)
                            .cloned(),
                    )
                };
                if let Some(seg_meta) = seg_opt {
                    let (lo, hi) = compute_mad_bounds(&dir, &seg_meta, &cat.signal, k)?;
                    Some(OutlierFilter::Mad { k, lo, hi })
                } else {
                    Some(OutlierFilter::Mad {
                        k,
                        lo: f64::NEG_INFINITY,
                        hi: f64::INFINITY,
                    })
                }
            }
            other => {
                return Err(CoreError::bad_config(format!(
                    "不支持的异常值剔除模式：`{other}`（合法值：off / range / spike / mad）"
                )));
            }
        };

        let is_cached = {
            let mut state = self.lock_state();
            if state.closed {
                return Ok((None, SignalStats::default(), true));
            }
            match &new_filter {
                Some(flt) => {
                    state.signal_filters.insert(key.to_string(), flt.clone());
                }
                None => {
                    state.signal_filters.remove(key);
                }
            }
            state
                .meta
                .has_signal(cat.channel, cat.frame_id, &cat.signal.name)
        };

        if !is_cached {
            return Ok((new_filter, SignalStats::default(), true));
        }

        let wanted = vec![key.to_string()];
        let (built, time_index) = self.build_for_message(msg_key, &wanted)?;
        let mut out_stats = SignalStats::default();
        let protect: BTreeSet<String> = wanted.into_iter().collect();
        let mut state = self.lock_state();
        if state.closed {
            return Ok((new_filter, out_stats, true));
        }
        if let Some(idx) = time_index {
            state.time_indices.insert(msg_key, Arc::new(idx));
        }
        for (built_key, entry) in built {
            if built_key == key {
                out_stats = entry.stats;
            }
            state.insert_pyramid(built_key, entry, &protect);
        }
        Ok((new_filter, out_stats, false))
    }

    /// 全量统计（缺失金字塔按 `(channel, frame_id)` 批量构建，避免同报文多信号重读 N 遍缓存）。
    fn stats_impl(&self, keys: &[String]) -> Result<Vec<StatRow>, CoreError> {
        let wanted: Vec<String> = if keys.is_empty() {
            let state = self.lock_state();
            state.active.iter().cloned().collect()
        } else {
            keys.to_vec()
        };
        let known_computed: HashSet<String> = {
            let state = self.lock_state();
            state
                .computed
                .keys()
                .chain(state.pending_computed.keys())
                .cloned()
                .collect()
        };
        let unknown: Vec<&str> = wanted
            .iter()
            .filter(|key| {
                !self.catalog_by_key.contains_key(key.as_str())
                    && !known_computed.contains(key.as_str())
            })
            .map(String::as_str)
            .collect();
        if !unknown.is_empty() {
            return Err(CoreError::bad_config(format!(
                "未知信号 key：{}（请用 info().signals[*].key 的取值）",
                unknown.join("、")
            )));
        }

        // 先按报文分组找出尚未建金字塔的已缓存信号，每条报文只读一遍 .bin。
        let mut missing_by_msg: BTreeMap<(u32, u32), Vec<String>> = BTreeMap::new();
        {
            let mut state = self.lock_state();
            for key in &wanted {
                if state.pyramids.contains_key(key) {
                    state.touch_pyramid(key);
                } else if let Some(&index) = self.catalog_by_key.get(key) {
                    let catalog = &self.catalog[index];
                    missing_by_msg
                        .entry((catalog.channel, catalog.frame_id))
                        .or_default()
                        .push(key.clone());
                }
            }
        }
        let mut transient_built: HashMap<String, SignalStats> = HashMap::new();
        let stat_jobs: Vec<((u32, u32), Vec<String>)> = missing_by_msg.into_iter().collect();
        let stat_batches: Vec<Result<((u32, u32), Vec<String>, Vec<(String, PyramidEntry)>, Option<CoarseTimeIndex>), CoreError>> =
            if stat_jobs.len() > 1 {
                stat_jobs
                    .into_par_iter()
                    .map(|(message_key, batch_keys)| {
                        let (built, idx) = self.build_for_message(message_key, &batch_keys)?;
                        Ok((message_key, batch_keys, built, idx))
                    })
                    .collect()
            } else {
                stat_jobs
                    .into_iter()
                    .map(|(message_key, batch_keys)| {
                        let (built, idx) = self.build_for_message(message_key, &batch_keys)?;
                        Ok((message_key, batch_keys, built, idx))
                    })
                    .collect()
            };
        for batch_res in stat_batches {
            let (message_key, batch_keys, built, time_index) = batch_res?;
            let protect: BTreeSet<String> = batch_keys.into_iter().collect();
            let mut state = self.lock_state();
            if state.closed {
                for (built_key, entry) in built {
                    transient_built.insert(built_key, entry.stats);
                }
            } else {
                if let Some(idx) = time_index {
                    state.time_indices.insert(message_key, Arc::new(idx));
                }
                for (built_key, entry) in built {
                    transient_built.insert(built_key.clone(), entry.stats);
                    state.insert_pyramid(built_key, entry, &protect);
                }
            }
        }

        let state = self.lock_state();
        let mut out = Vec::with_capacity(wanted.len());
        for key in wanted {
            if let Some(comp) = state.computed.get(&key) {
                out.push(StatRow {
                    key,
                    stats: comp.stats,
                    pending: false,
                });
            } else if let Some(entry) = state.pyramids.get(&key) {
                out.push(StatRow {
                    key,
                    stats: entry.stats,
                    pending: false,
                });
            } else if let Some(&stats) = transient_built.get(&key) {
                out.push(StatRow {
                    key,
                    stats,
                    pending: false,
                });
            } else {
                out.push(StatRow {
                    key,
                    stats: SignalStats::default(),
                    pending: true,
                });
            }
        }
        Ok(out)
    }

    /// 自定义 X-Y 轴取数：基于已落盘帧缓存对 `x_key` 与 `y_keys` 做时间对齐与二维栅格抽稀。
    #[allow(clippy::too_many_arguments)]
    fn compute_xy_series(
        &self,
        x_key: &str,
        y_keys: &[String],
        t0: f64,
        t1: f64,
        align_mode: &str,
        max_points: usize,
        grid_w: usize,
        grid_h: usize,
    ) -> Result<XyData, CoreError> {
        let (closed, dir, format, meta, time_indices, signal_filters, computed_map) = {
            let state = self.lock_state();
            (
                state.closed,
                state.dir.clone(),
                state.time_format,
                Arc::clone(&state.meta),
                state.time_indices.clone(),
                state.signal_filters.clone(),
                state.computed.clone(),
            )
        };
        let empty = |truncated: bool| XyData {
            x_key: x_key.to_string(),
            x_min: f64::NAN,
            x_max: f64::NAN,
            series: Vec::new(),
            truncated,
        };
        if closed || y_keys.is_empty() {
            return Ok(empty(false));
        }

        let (t0, t1) = if t0 <= t1 { (t0, t1) } else { (t1, t0) };
        let raw_min = if meta.t_min.is_finite() {
            meta.t_min
        } else {
            0.0
        };
        let raw_t0 = to_raw_seconds(t0, raw_min, format);
        let raw_t1 = to_raw_seconds(t1, raw_min, format);
        if !raw_t0.is_finite() || !raw_t1.is_finite() || raw_t1 < raw_t0 {
            return Ok(empty(true));
        }

        let mut x_samples = if let Some(x_comp) = computed_map.get(x_key) {
            read_computed_window_samples(x_comp, raw_t0, raw_t1, true, true)
        } else {
            let Some(&x_idx) = self.catalog_by_key.get(x_key) else {
                return Ok(empty(false));
            };
            let x_cat = &self.catalog[x_idx];
            let Some(x_meta) =
                meta.segment_for_signal(x_cat.channel, x_cat.frame_id, &x_cat.signal.name)
            else {
                return Ok(empty(true));
            };
            if x_meta.frames == 0 {
                return Ok(empty(false));
            }
            let x_coarse = time_indices
                .get(&(x_cat.channel, x_cat.frame_id))
                .map(|a| a.as_ref());
            read_signal_window_samples(
                &dir,
                x_meta,
                &x_cat.signal,
                raw_t0,
                raw_t1,
                true,
                true,
                x_coarse,
            )?
        };
        filter_time_value_stream(&mut x_samples, signal_filters.get(x_key));
        if x_samples.is_empty() {
            return Ok(empty(false));
        }

        // 按报文分组 Y 信号（同报文只读一遍 .bin），保留调用方顺序；计算信号直接从内存读取。
        let mut by_msg: BTreeMap<(u32, u32), Vec<(usize, String, Arc<SignalPlan>)>> =
            BTreeMap::new();
        let mut computed_y: Vec<(usize, String, Arc<ComputedSignalData>)> = Vec::new();
        let mut any_missing = false;
        let mut valid_count = 0usize;
        for (ord, yk) in y_keys.iter().enumerate() {
            if let Some(y_comp) = computed_map.get(yk) {
                computed_y.push((ord, yk.clone(), Arc::clone(y_comp)));
                valid_count += 1;
                continue;
            }
            let Some(&y_idx) = self.catalog_by_key.get(yk) else {
                continue;
            };
            let y_cat = &self.catalog[y_idx];
            if meta
                .segment_for_signal(y_cat.channel, y_cat.frame_id, &y_cat.signal.name)
                .is_none()
            {
                any_missing = true;
                continue;
            }
            by_msg
                .entry((y_cat.channel, y_cat.frame_id))
                .or_default()
                .push((ord, yk.clone(), Arc::clone(&y_cat.signal)));
            valid_count += 1;
        }
        if valid_count == 0 {
            return Ok(empty(any_missing));
        }

        let linear = align_mode.eq_ignore_ascii_case("linear");
        let cap_points = max_points.clamp(64, 100_000);
        let gw = grid_w.clamp(32, 4096);
        let gh = grid_h.clamp(32, 4096);
        let jobs: Vec<((u32, u32), Vec<(usize, String, Arc<SignalPlan>)>)> =
            by_msg.into_iter().collect();

        let process_y_msg = |((ch, fid), entries): &((u32, u32), Vec<(usize, String, Arc<SignalPlan>)>)|
         -> Result<Vec<(usize, XySeriesItem, f64, f64)>, CoreError> {
            let mut local = Vec::with_capacity(entries.len());
            if *ch == crate::mdf3::MDF_VIRTUAL_CHANNEL {
                for (ord, yk, sig) in entries {
                    let Some(y_meta) = meta.segment_for_signal(*ch, *fid, &sig.name) else {
                        continue;
                    };
                    if y_meta.frames == 0 {
                        continue;
                    }
                    let mut y_stream = read_signal_window_samples(
                        &dir,
                        y_meta,
                        sig,
                        raw_t0,
                        raw_t1,
                        false,
                        false,
                        None,
                    )?;
                    filter_time_value_stream(&mut y_stream, signal_filters.get(yk));
                    let (item, xlo, xhi) = align_and_decimate_xy(
                        yk,
                        &x_samples,
                        &y_stream,
                        linear,
                        raw_min,
                        format,
                        cap_points,
                        gw,
                        gh,
                    );
                    local.push((*ord, item, xlo, xhi));
                }
                return Ok(local);
            }
            let Some(y_meta) = meta.message(*ch, *fid) else {
                return Ok(Vec::new());
            };
            if y_meta.frames == 0 {
                return Ok(Vec::new());
            }
            let y_coarse = time_indices.get(&(*ch, *fid)).map(|a| a.as_ref());
            let sigs: Vec<Arc<SignalPlan>> = entries.iter().map(|(_, _, s)| Arc::clone(s)).collect();
            let mut streams = read_multi_signal_window_samples(
                &dir,
                y_meta,
                &sigs,
                raw_t0,
                raw_t1,
                y_coarse,
            )?;
            for (slot, (ord, key, _)) in entries.iter().enumerate() {
                filter_time_value_stream(&mut streams[slot], signal_filters.get(key));
                let y_samples = &streams[slot];
                let (item, xmin, xmax) = align_and_decimate_xy(
                    key,
                    &x_samples,
                    y_samples,
                    linear,
                    raw_min,
                    format,
                    cap_points,
                    gw,
                    gh,
                );
                local.push((*ord, item, xmin, xmax));
            }
            Ok(local)
        };

        let batches: Vec<Result<Vec<(usize, XySeriesItem, f64, f64)>, CoreError>> =
            if jobs.len() > 1 {
                jobs.par_iter().map(process_y_msg).collect()
            } else {
                jobs.iter().map(process_y_msg).collect()
            };

        let mut ordered: Vec<(usize, XySeriesItem)> = Vec::with_capacity(valid_count);
        let mut global_xmin = f64::INFINITY;
        let mut global_xmax = f64::NEG_INFINITY;
        for batch in batches {
            for (ord, item, xmin, xmax) in batch? {
                if xmin.is_finite() && xmin < global_xmin {
                    global_xmin = xmin;
                }
                if xmax.is_finite() && xmax > global_xmax {
                    global_xmax = xmax;
                }
                ordered.push((ord, item));
            }
        }
        for (ord, yk, y_comp) in computed_y {
            let mut y_stream = read_computed_window_samples(&y_comp, raw_t0, raw_t1, false, false);
            filter_time_value_stream(&mut y_stream, signal_filters.get(&yk));
            let (item, xmin, xmax) = align_and_decimate_xy(
                &yk, &x_samples, &y_stream, linear, raw_min, format, cap_points, gw, gh,
            );
            if xmin.is_finite() && xmin < global_xmin {
                global_xmin = xmin;
            }
            if xmax.is_finite() && xmax > global_xmax {
                global_xmax = xmax;
            }
            ordered.push((ord, item));
        }
        ordered.sort_by_key(|(ord, _)| *ord);
        let series: Vec<XySeriesItem> = ordered.into_iter().map(|(_, item)| item).collect();
        Ok(XyData {
            x_key: x_key.to_string(),
            x_min: if global_xmin.is_finite() { global_xmin } else { f64::NAN },
            x_max: if global_xmax.is_finite() { global_xmax } else { f64::NAN },
            series,
            truncated: any_missing,
        })
    }

    /// v0.11：解析 JSON 规范并在原始帧缓存样本上求值计算信号。
    fn evaluate_computed_from_json(&self, spec_json: &str) -> Result<ComputedSignalData, CoreError> {
        self.evaluate_computed_from_json_inner(spec_json, false)
    }

    fn evaluate_computed_from_json_inner(
        &self,
        spec_json: &str,
        allow_empty_prefetched: bool,
    ) -> Result<ComputedSignalData, CoreError> {
        let spec = computed::parse_computed_spec(spec_json)?;
        let ref_keys = computed::collect_referenced_keys(&spec);
        if ref_keys.is_empty() {
            return Err(CoreError::bad_config("计算公式至少需要引用一个输入信号"));
        }
        let (dir, meta, existing_computed, prefetched_msgs) = {
            let state = self.lock_state();
            if state.closed {
                return Err(CoreError::bad_config("预览会话已关闭"));
            }
            (
                state.dir.clone(),
                Arc::clone(&state.meta),
                state.computed.clone(),
                if allow_empty_prefetched {
                    state.prefetched_messages.clone()
                } else {
                    HashSet::new()
                },
            )
        };

        // 按报文分组读取原始样本（同报文多个信号只读一遍 .bin；已定义的计算信号支持链式引用）
        let mut by_msg: BTreeMap<(u32, u32), Vec<(String, Arc<SignalPlan>)>> = BTreeMap::new();
        let mut raw_streams: HashMap<String, Vec<(f64, f64)>> = HashMap::new();
        for key in &ref_keys {
            if key == &spec.key {
                return Err(CoreError::bad_config(format!(
                    "计算信号 `{key}` 不能递归引用自身"
                )));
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
                    "计算公式引用的信号 `{key}` 不存在于当前 DBC 中"
                )));
            };
            let cat = &self.catalog[idx];
            if meta
                .segment_for_signal(cat.channel, cat.frame_id, &cat.signal.name)
                .is_none()
            {
                if allow_empty_prefetched && prefetched_msgs.contains(&(cat.channel, cat.frame_id)) {
                    raw_streams.insert(key.clone(), Vec::new());
                    continue;
                }
                return Err(CoreError::bad_config(format!(
                    "输入信号 `{key}` 尚未进入帧缓存（确定保存后将自动后台增量加载）"
                )));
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
            }
        }

        let (times, values) = computed::evaluate_computed_signal(&spec, &raw_streams)?;
        let (pyramid, stats) = build_computed_pyramid_and_stats(&values);
        Ok(ComputedSignalData {
            key: spec.key,
            name: spec.name,
            unit: spec.unit.filter(|u| !u.trim().is_empty()),
            expr_text: spec.expr_text,
            times,
            values,
            stats,
            pyramid,
        })
    }
}

/// `compute_view` 的锁内快照：全部是 `Arc` / 克隆句柄，不包含任何文件 I/O。
struct ViewSnapshot {
    closed: bool,
    time_info: TimeInfo,
    dir: PathBuf,
    format: TimeFormat,
    meta: Arc<CacheMeta>,
    by_message: BTreeMap<(u32, u32), Vec<(String, Arc<PyramidEntry>, Arc<SignalPlan>)>>,
    computed: Vec<Arc<ComputedSignalData>>,
    time_indices: HashMap<(u32, u32), Arc<CoarseTimeIndex>>,
    signal_filters: HashMap<String, OutlierFilter>,
    /// `active` 中尚无金字塔的信号数（未就绪 = 真缺数据）。
    pending: u64,
    /// 合并外部数据源的断档（按信号 key，会话 raw 坐标）。
    external_gaps: HashMap<String, Vec<(f64, f64)>>,
}

/// `view()` 期间的读盘/解码错误记账（A6：不许静默）。
#[derive(Debug, Default)]
struct ViewDiag {
    errors: u64,
    first: Option<String>,
}

impl ViewDiag {
    fn record(&mut self, text: String) {
        self.errors = self.errors.saturating_add(1);
        if self.first.is_none() {
            self.first = Some(text);
        }
    }
}

/// `info()` 的锁内快照。
struct InfoSnapshot {
    time_info: TimeInfo,
    files: Vec<String>,
    cache_bytes: u64,
    cache_hit: bool,
    evicted_bytes: u64,
    warnings: Vec<String>,
    message_set: BTreeSet<(u32, u32)>,
    cached_signals: BTreeSet<(u32, u32, String)>,
    pyramid_bytes: u64,
    /// 当前生效的预算（测试下会被压小，见 [`PYRAMID_BUDGET_LIMIT`]）。
    pyramid_budget_bytes: u64,
    prefetch_busy: bool,
    computed: Vec<Arc<ComputedSignalData>>,
}

impl InfoSnapshot {
    fn is_signal_cached(&self, channel: u32, frame_id: u32, sig_name: &str) -> bool {
        self.message_set.contains(&(channel, frame_id))
            || self
                .cached_signals
                .contains(&(channel, frame_id, sig_name.to_string()))
    }
}

/// `stats()` 的一行：未就绪时 `pending = true` 且 `count == 0`（保持与入参等长）。
#[derive(Debug, Clone)]
pub(super) struct StatRow {
    pub(super) key: String,
    pub(super) stats: SignalStats,
    pending: bool,
}

fn now_millis() -> u64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|duration| duration.as_millis().min(u64::MAX as u128) as u64)
        .unwrap_or(0)
}

// ---------------------------------------------------------------------------
// 打开
// ---------------------------------------------------------------------------

/// 打开一个 PlotSession（Rust 侧；PyO3 胶水见 `lib.rs::open_plot_session`）。
pub fn open_session(
    config: SessionConfig,
    progress: &dyn Fn(Progress),
) -> Result<PlotSession, CoreError> {
    open_session_cancellable(config, progress, &|_| {}, &|| false, &[], &|_| {})
}

/// 与 [`open_session`] 相同，支持字节进度上报、即时取消钩子与边加载边出图渐进快照。
pub fn open_session_cancellable(
    config: SessionConfig,
    progress: &dyn Fn(Progress),
    on_bytes: &(dyn Fn(u64) + Sync),
    abort: &(dyn Fn() -> bool + Sync),
    preview_keys: &[String],
    on_preview: &dyn Fn(frame_cache::PartialPreviewSnapshot),
) -> Result<PlotSession, CoreError> {
    frame_cache::validate_budget(config.cache_budget_mb)?;

    let (mut catalog_plan, dbc_errors, dbc_notes) =
        DecodePlan::build_lenient(&config.dbc_by_channel, &Selection::default());
    // 合并 INCA `.dat` / MDF 3.x 文件自带的通道组与信号定义（无需 DBC）。
    let mut mdf_files: Vec<crate::mdf3::Mdf3File> = Vec::new();
    for p in &config.blf_paths {
        if crate::mdf3::is_mdf3_path(p) {
            if let Ok(mdf) = crate::mdf3::Mdf3File::open(p) {
                mdf_files.push(mdf);
            }
        }
    }
    if !mdf_files.is_empty() {
        catalog_plan.extend_messages(crate::mdf3::build_mdf_message_plans(&mdf_files));
    }
    if catalog_plan.is_empty() {
        return Err(CoreError::new(
            EMPTY_RESULT,
            crate::empty_selection_message(&config.selection, &config.dbc_by_channel, &dbc_errors),
        ));
    }
    let cache_plan = catalog_plan.filter(&config.selection);
    if !config.selection.channels.is_empty() && cache_plan.is_empty() {
        return Err(CoreError::new(
            EMPTY_RESULT,
            crate::empty_selection_message(&config.selection, &config.dbc_by_channel, &dbc_errors),
        ));
    }

    let mut messages: BTreeMap<(u32, u32), Arc<MessagePlan>> = BTreeMap::new();
    for message in catalog_plan.messages() {
        messages.insert(
            (message.channel, message.frame_id),
            Arc::new(message.clone()),
        );
    }

    let mut initial: Vec<&MessagePlan> = if config.selection.channels.is_empty() {
        catalog_plan.messages().collect()
    } else {
        cache_plan.messages().collect()
    };
    initial.sort_by_key(|message| (message.channel, message.frame_id));

    let signal_keys = signal_keys::SignalKeys::from_catalog(catalog_plan.messages());
    let mut catalog: Vec<CatalogSignal> = Vec::new();
    for message in catalog_plan.messages() {
        for signal in &message.signals {
            let key = signal_keys.key(message, &signal.name);
            catalog.push(CatalogSignal {
                key,
                channel: message.channel,
                message: message.name.clone(),
                frame_id: message.frame_id,
                unit: if signal.unit.is_empty() {
                    None
                } else {
                    Some(signal.unit.clone())
                },
                signal: Arc::new(signal.clone()),
            });
        }
    }
    catalog.sort_by(|a, b| a.key.cmp(&b.key));
    let mut catalog_by_key = HashMap::new();
    for (index, signal) in catalog.iter().enumerate() {
        catalog_by_key.insert(signal.key.clone(), index);
    }

    let preview_specs: Vec<frame_cache::StreamingSignalSpec> = preview_keys
        .iter()
        .take(12)
        .filter_map(|key| catalog_by_key.get(key).map(|&i| &catalog[i]))
        .map(|sig| frame_cache::StreamingSignalSpec {
            key: sig.key.clone(),
            channel: sig.channel,
            frame_id: sig.frame_id,
            message: sig.message.clone(),
            unit: sig.unit.clone().unwrap_or_default(),
            signal: Arc::clone(&sig.signal),
        })
        .collect();

    let options = CacheOptions {
        blf_paths: &config.blf_paths,
        dbc_by_channel: &config.dbc_by_channel,
        cache_dir: &config.cache_dir,
        budget_mb: config.cache_budget_mb,
    };
    let opened = frame_cache::open_cache_with_hooks(
        &options,
        &initial,
        progress,
        on_bytes,
        abort,
        &preview_specs,
        on_preview,
    )?;
    let key = opened
        .dir
        .file_name()
        .and_then(|name| name.to_str())
        .unwrap_or_default()
        .to_string();
    let missing = opened.missing.clone();
    let evicted_bytes = opened.evicted_bytes;

    let mut warnings: Vec<String> = dbc_errors
        .iter()
        .map(|(&channel, err)| {
            format!(
                "通道 {channel} 的 DBC 解析失败，已跳过该通道（原因：{}）",
                err.message
            )
        })
        .collect();
    for (channel, notes) in &dbc_notes {
        let label = config
            .dbc_by_channel
            .get(channel)
            .and_then(|path| path.file_name())
            .map(|name| name.to_string_lossy().to_string())
            .unwrap_or_else(|| format!("通道 {channel}"));
        for note in notes {
            warnings.push(format!("DBC「{label}」：{note}"));
        }
    }
    warnings.extend(opened.meta.warnings.clone());

    // A3：在 key 目录写一份租约，`enforce_lru` 看到任何 `.inuse-*` 就跳过该 key。
    let lease = frame_cache::acquire_lease(&opened.dir);

    let base_times = SessionState::base_times_from_meta(&opened.meta);
    let state = SessionState {
        meta: Arc::new(opened.meta),
        dir: opened.dir,
        cache_hit: opened.cache_hit,
        evicted_bytes,
        active: BTreeSet::new(),
        pyramids: HashMap::new(),
        time_indices: HashMap::new(),
        pyramid_bytes: 0,
        pyramid_used: HashMap::new(),
        pyramid_seen: std::collections::HashSet::new(),
        pyramid_evictions: 0,
        pyramid_evicted_bytes: 0,
        pyramid_rebuilds: 0,
        time_format: config.time_format,
        prefetch: PrefetchStatus::default(),
        prefetch_queue: BTreeSet::new(),
        prefetch_mdf_signals: HashSet::new(),
        prefetched_messages: HashSet::new(),
        warnings,
        view_errors: 0,
        view_error_first: None,
        signal_filters: HashMap::new(),
        computed: HashMap::new(),
        pending_computed: BTreeMap::new(),
        external_sources: HashMap::new(),
        base_times,
        closed: false,
    };

    let inner = Arc::new(SessionInner {
        state: Mutex::new(state),
        cache_dir: config.cache_dir,
        key,
        blf_paths: config.blf_paths,
        dbc_by_channel: config.dbc_by_channel,
        budget_mb: config.cache_budget_mb,
        catalog,
        catalog_by_key,
        messages,
        lease: Mutex::new(lease),
        last_touch_millis: AtomicU64::new(now_millis()),
        prefetch_bytes_done: AtomicU64::new(0),
        prefetch_bytes_total: AtomicU64::new(0),
    });

    // 部分命中：open 已立即返回；缺失段转后台预取（不阻塞调用方）。
    if !missing.is_empty() {
        {
            let mut state = inner.lock_state();
            for message_key in missing {
                state.prefetch_queue.insert(message_key);
            }
        }
        start_prefetch(Arc::clone(&inner));
    }

    Ok(PlotSession { inner })
}

impl Drop for SessionInner {
    fn drop(&mut self) {
        // 会话对象被释放时也尽力清租约（`close()` 已清过则这里是 None）。
        let lease = self
            .lease
            .lock()
            .unwrap_or_else(|poison| poison.into_inner())
            .take();
        if let Some(path) = lease {
            frame_cache::release_lease(&path);
        }
    }
}

// ---------------------------------------------------------------------------
// PyO3 类
// ---------------------------------------------------------------------------

/// Python 侧 `PlotSession`。
#[pyclass(module = "fast_blf_core", name = "PlotSession")]
pub struct PlotSession {
    inner: Arc<SessionInner>,
}

/// 在 PyO3 边界统一拦截内部 panic，转成结构化 `CoreError`（防止 PyO3 `PanicException` 穿透 Python `except Exception:`）。
fn catch_session_panic<T, F>(stage: &str, f: F) -> Result<T, CoreError>
where
    F: FnOnce() -> Result<T, CoreError>,
{
    match catch_unwind(AssertUnwindSafe(f)) {
        Ok(res) => res,
        Err(payload) => {
            let reason = payload
                .downcast_ref::<&str>()
                .copied()
                .or_else(|| payload.downcast_ref::<String>().map(String::as_str))
                .unwrap_or("unknown panic");
            Err(CoreError::export_internal(format!(
                "预览会话内部异常（{stage}）：{reason}"
            )))
        }
    }
}

#[pymethods]
impl PlotSession {
    /// 打开后立刻可用：时间范围、文件、缓存字节、信号清单。
    ///
    /// 锁全在 `py.detach` 里拿：预取线程持 state 锁时，UI 线程调用 `info()`
    /// 不会带着 GIL 等锁（那会把 Qt 事件循环一起冻住）。
    pub fn info<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let inner = Arc::clone(&self.inner);
        let snapshot = py.detach(move || inner.info_snapshot());
        let out = PyDict::new(py);
        let time_info = &snapshot.time_info;
        out.set_item("t_min", time_info.t_min)?;
        out.set_item("t_max", time_info.t_max)?;
        out.set_item("t_min_str", time_info.t_min_str.as_deref())?;
        out.set_item("t_max_str", time_info.t_max_str.as_deref())?;
        out.set_item("t_axis", axis_to_pylist(py, &time_info.t_axis)?)?;
        out.set_item("files", &snapshot.files)?;
        out.set_item("cache_bytes", snapshot.cache_bytes)?;
        out.set_item("cache_hit", snapshot.cache_hit)?;
        out.set_item("evicted_bytes", snapshot.evicted_bytes)?;

        let signals = PyList::empty(py);
        for signal in &self.inner.catalog {
            let item = PyDict::new(py);
            item.set_item("channel", signal.channel)?;
            item.set_item("frame_id", signal.frame_id)?;
            item.set_item("message", &signal.message)?;
            item.set_item("signal", &signal.signal.name)?;
            item.set_item("unit", signal.unit.as_deref())?;
            item.set_item(
                "cached",
                snapshot.is_signal_cached(signal.channel, signal.frame_id, &signal.signal.name),
            )?;
            // 全链路唯一标识，与 stats/add_signals/remove_signals 入参一致。
            item.set_item("key", &signal.key)?;
            item.set_item("factor", signal.signal.factor)?;
            item.set_item("offset", signal.signal.offset)?;
            if !signal.signal.enum_values.is_empty() {
                let ev_dict = PyDict::new(py);
                for (raw_val, desc) in &signal.signal.enum_values {
                    ev_dict.set_item(*raw_val, desc)?;
                }
                item.set_item("enum_values", ev_dict)?;
            }
            signals.append(item)?;
        }
        for comp in &snapshot.computed {
            let item = PyDict::new(py);
            item.set_item("channel", 0u32)?;
            item.set_item("message", "计算信号")?;
            item.set_item("signal", &comp.name)?;
            item.set_item("unit", comp.unit.as_deref())?;
            item.set_item("cached", true)?;
            item.set_item("computed", true)?;
            item.set_item("expr_text", &comp.expr_text)?;
            item.set_item("key", &comp.key)?;
            signals.append(item)?;
        }
        out.set_item("signals", signals)?;
        out.set_item("warnings", snapshot.warnings)?;
        out.set_item("pyramid_bytes", snapshot.pyramid_bytes)?;
        out.set_item("pyramid_budget_bytes", snapshot.pyramid_budget_bytes)?;
        out.set_item("prefetch_busy", snapshot.prefetch_busy)?;
        Ok(out)
    }

    /// 轻量版 `info()`：仅序列化指定 `keys`（或为空时序列化当前 `active` 信号），
    /// 避免在 2 万信号 DBC 上持 GIL 全量构造 PyDict 导致 UI 卡顿。
    pub fn info_for_keys<'py>(
        &self,
        py: Python<'py>,
        items: &Bound<'py, PyAny>,
    ) -> PyResult<Bound<'py, PyDict>> {
        let keys = extract_keys(items)?;
        let inner = Arc::clone(&self.inner);
        let (snapshot, target_keys) = py.detach(move || {
            let snap = inner.info_snapshot();
            let chosen: Vec<String> = if keys.is_empty() {
                let state = inner.lock_state();
                state.active.iter().cloned().collect()
            } else {
                keys
            };
            (snap, chosen)
        });
        let out = PyDict::new(py);
        let time_info = &snapshot.time_info;
        out.set_item("t_min", time_info.t_min)?;
        out.set_item("t_max", time_info.t_max)?;
        out.set_item("t_min_str", time_info.t_min_str.as_deref())?;
        out.set_item("t_max_str", time_info.t_max_str.as_deref())?;
        out.set_item("t_axis", axis_to_pylist(py, &time_info.t_axis)?)?;
        out.set_item("files", &snapshot.files)?;
        out.set_item("cache_bytes", snapshot.cache_bytes)?;
        out.set_item("cache_hit", snapshot.cache_hit)?;
        out.set_item("evicted_bytes", snapshot.evicted_bytes)?;

        let signals = PyList::empty(py);
        let mut seen = HashSet::with_capacity(target_keys.len());
        let comp_by_key: HashMap<&str, &Arc<ComputedSignalData>> = snapshot
            .computed
            .iter()
            .map(|c| (c.key.as_str(), c))
            .collect();
        for key in &target_keys {
            if !seen.insert(key.as_str()) {
                continue;
            }
            if let Some(comp) = comp_by_key.get(key.as_str()) {
                let item = PyDict::new(py);
                item.set_item("channel", 0u32)?;
                item.set_item("message", "计算信号")?;
                item.set_item("signal", &comp.name)?;
                item.set_item("unit", comp.unit.as_deref())?;
                item.set_item("cached", true)?;
                item.set_item("computed", true)?;
                item.set_item("expr_text", &comp.expr_text)?;
                item.set_item("key", &comp.key)?;
                signals.append(item)?;
                continue;
            }
            let Some(&idx) = self.inner.catalog_by_key.get(key.as_str()) else {
                continue;
            };
            let signal = &self.inner.catalog[idx];
            let item = PyDict::new(py);
            item.set_item("channel", signal.channel)?;
            item.set_item("frame_id", signal.frame_id)?;
            item.set_item("message", &signal.message)?;
            item.set_item("signal", &signal.signal.name)?;
            item.set_item("unit", signal.unit.as_deref())?;
            item.set_item(
                "cached",
                snapshot.is_signal_cached(signal.channel, signal.frame_id, &signal.signal.name),
            )?;
            item.set_item("key", &signal.key)?;
            item.set_item("factor", signal.signal.factor)?;
            item.set_item("offset", signal.signal.offset)?;
            if !signal.signal.enum_values.is_empty() {
                let ev_dict = PyDict::new(py);
                for (raw_val, desc) in &signal.signal.enum_values {
                    ev_dict.set_item(*raw_val, desc)?;
                }
                item.set_item("enum_values", ev_dict)?;
            }
            signals.append(item)?;
        }
        out.set_item("signals", signals)?;
        out.set_item("warnings", snapshot.warnings)?;
        out.set_item("pyramid_bytes", snapshot.pyramid_bytes)?;
        out.set_item("pyramid_budget_bytes", snapshot.pyramid_budget_bytes)?;
        out.set_item("prefetch_busy", snapshot.prefetch_busy)?;
        Ok(out)
    }

    /// 轻量时间边界查询（O(1)，不序列化全量 DBC 信号目录，用于切换时间口径探测）。
    pub fn time_bounds<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let inner = Arc::clone(&self.inner);
        let time_info = py.detach(move || {
            let state = inner.lock_state();
            TimeInfo::from_meta(&state.meta, state.time_format)
        });
        let out = PyDict::new(py);
        out.set_item("t_min", time_info.t_min)?;
        out.set_item("t_max", time_info.t_max)?;
        out.set_item("t_min_str", time_info.t_min_str.as_deref())?;
        out.set_item("t_max_str", time_info.t_max_str.as_deref())?;
        out.set_item("t_axis", axis_to_pylist(py, &time_info.t_axis)?)?;
        Ok(out)
    }

    /// 纯显示层切换：只改枚举，零解码、零 I/O（≤16 ms）。
    pub fn set_time_format(&self, format: &str) -> PyResult<()> {
        let parsed = TimeFormat::parse(format).ok_or_else(|| {
            CoreError::bad_config(format!(
                "config 字段 `time_format` 非法：`{format}`（合法值：{}）",
                TimeFormat::VALID.join(" / ")
            ))
        })?;
        let inner = Arc::clone(&self.inner);
        let applied = Python::try_attach(|py| {
            let inner = Arc::clone(&inner);
            py.detach(move || {
                let mut state = inner.lock_state();
                state.time_format = parsed;
            })
        });
        if applied.is_none() {
            let mut state = self.inner.lock_state();
            state.time_format = parsed;
        }
        Ok(())
    }

    /// 已缓存信号立即生效；未缓存报文转后台预取。
    pub fn add_signals<'py>(
        &self,
        py: Python<'py>,
        items: &Bound<'py, PyAny>,
    ) -> PyResult<Bound<'py, PyDict>> {
        let keys = extract_keys(items)?;
        let inner = Arc::clone(&self.inner);
        let (added, pending) =
            py.detach(move || catch_session_panic("add_signals", || inner.add_signals_with_arc(&keys)))?;
        let out = PyDict::new(py);
        out.set_item("added", added)?;
        out.set_item("pending", pending)?;
        Ok(out)
    }

    /// 只影响绘制与统计。
    pub fn remove_signals<'py>(
        &self,
        py: Python<'py>,
        items: &Bound<'py, PyAny>,
    ) -> PyResult<Bound<'py, PyDict>> {
        let keys = extract_keys(items)?;
        let inner = Arc::clone(&self.inner);
        let removed = py.detach(move || {
            let mut state = inner.lock_state();
            let mut removed = 0u64;
            for key in &keys {
                if state.active.remove(key) {
                    removed += 1;
                }
            }
            removed
        });
        let out = PyDict::new(py);
        out.set_item("removed", removed)?;
        Ok(out)
    }

    pub fn prefetch_status<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let inner = Arc::clone(&self.inner);
        let (busy, done, total, message, bytes_done, bytes_total) = py.detach(move || {
            let state = inner.lock_state();
            (
                state.prefetch.busy,
                state.prefetch.done,
                state.prefetch.total,
                state.prefetch.message.clone(),
                inner.prefetch_bytes_done.load(Ordering::Relaxed),
                inner.prefetch_bytes_total.load(Ordering::Relaxed),
            )
        });
        let out = PyDict::new(py);
        out.set_item("busy", busy)?;
        out.set_item("done", done)?;
        out.set_item("total", total)?;
        out.set_item("message", message)?;
        out.set_item("bytes_done", bytes_done)?;
        out.set_item("bytes_total", bytes_total)?;
        Ok(out)
    }

    /// 自定义 X-Y 轴绘图取数：基于已落盘帧缓存对 `x_key` 与 `y_keys` 做时间对齐与二维栅格抽稀。
    #[pyo3(signature = (x_key, y_keys, t0, t1, align_mode="zoh", max_points=8000, grid_w=1200, grid_h=800))]
    #[allow(clippy::too_many_arguments)]
    pub fn xy_series<'py>(
        &self,
        py: Python<'py>,
        x_key: &str,
        y_keys: &Bound<'py, PyAny>,
        t0: f64,
        t1: f64,
        align_mode: &str,
        max_points: usize,
        grid_w: usize,
        grid_h: usize,
    ) -> PyResult<Bound<'py, PyDict>> {
        let y_list = extract_keys(y_keys)?;
        let x_owned = x_key.to_string();
        let align_owned = align_mode.to_string();
        let inner = Arc::clone(&self.inner);
        let data = py.detach(move || {
            catch_session_panic("xy_series", || {
                inner.compute_xy_series(
                    &x_owned,
                    &y_list,
                    t0,
                    t1,
                    &align_owned,
                    max_points,
                    grid_w,
                    grid_h,
                )
            })
        })?;
        let out = PyDict::new(py);
        out.set_item("x_key", &data.x_key)?;
        out.set_item("x_min", data.x_min)?;
        out.set_item("x_max", data.x_max)?;
        out.set_item("truncated", data.truncated)?;
        let series = PyList::empty(py);
        for item in &data.series {
            let dict = PyDict::new(py);
            dict.set_item("key", &item.key)?;
            dict.set_item("x", PyList::new(py, item.x.iter().copied())?)?;
            dict.set_item("y", PyList::new(py, item.y.iter().copied())?)?;
            dict.set_item("t", PyList::new(py, item.t.iter().copied())?)?;
            dict.set_item("raw_count", item.raw_count)?;
            dict.set_item("y_min", item.y_min)?;
            dict.set_item("y_max", item.y_max)?;
            series.append(dict)?;
        }
        out.set_item("series", series)?;
        Ok(out)
    }

    /// Latest real cached enum value at each cursor time, without building a view.
    pub fn enum_samples(
        &self,
        py: Python<'_>,
        keys: &Bound<'_, PyList>,
        times: &Bound<'_, PyList>,
    ) -> PyResult<enum_readout::EnumSamples> {
        use enum_readout::{EnumReadout, MAX_KEYS, MAX_TIMES};
        if keys.len() > MAX_KEYS || times.len() > MAX_TIMES {
            return Err(CoreError::bad_config(format!(
                "enum_samples 最多接受 {MAX_KEYS} 个 keys、{MAX_TIMES} 个 times"
            ))
            .into());
        }
        let keys: Vec<String> = keys.extract()?;
        let times: Vec<f64> = times.extract()?;
        py.detach(move || {
            catch_session_panic("enum_samples", || {
                let snapshot = {
                    let state = self.inner.lock_state();
                    if state.closed {
                        return Ok(HashMap::new());
                    }
                    let mut snapshot = EnumReadout::new(
                        state.dir.clone(), Arc::clone(&state.meta), state.time_format,
                    );
                    for key in keys {
                        let Some(&index) = self.inner.catalog_by_key.get(&key) else { continue };
                        let signal = &self.inner.catalog[index];
                        let message = (signal.channel, signal.frame_id);
                        let filter = state.signal_filters.get(&key);
                        snapshot.add(message, key, &signal.signal, filter, state.time_indices.get(&message));
                    }
                    snapshot
                };
                snapshot.samples(&times)
            })
        })
        .map_err(Into::into)
    }

    pub fn view<'py>(
        &self,
        py: Python<'py>,
        t0: f64,
        t1: f64,
        width_px: usize,
    ) -> PyResult<Bound<'py, PyDict>> {
        self.view_for_keys(py, t0, t1, width_px, None, false)
    }

    /// Query a subset of active signals without changing the session or pyramids.
    pub fn view_keys<'py>(
        &self,
        py: Python<'py>,
        t0: f64,
        t1: f64,
        width_px: usize,
        keys: Vec<String>,
    ) -> PyResult<Bound<'py, PyDict>> {
        self.view_for_keys(
            py, t0, t1, width_px, Some(keys.into_iter().collect()), false,
        )
    }

    /// Same view as `view`, with t/min/max/mean in native-endian f64 byte buffers.
    /// Columns are immutable and can be read using memoryview(column).cast("d").
    pub fn view_packed<'py>(
        &self,
        py: Python<'py>,
        t0: f64,
        t1: f64,
        width_px: usize,
    ) -> PyResult<Bound<'py, PyDict>> {
        self.view_for_keys(py, t0, t1, width_px, None, true)
    }

    /// Packed equivalent of `view_keys`, retaining the same metadata and anchors.
    pub fn view_keys_packed<'py>(
        &self,
        py: Python<'py>,
        t0: f64,
        t1: f64,
        width_px: usize,
        keys: Vec<String>,
    ) -> PyResult<Bound<'py, PyDict>> {
        self.view_for_keys(
            py, t0, t1, width_px, Some(keys.into_iter().collect()), true,
        )
    }

    pub fn stats<'py>(
        &self,
        py: Python<'py>,
        items: &Bound<'py, PyAny>,
    ) -> PyResult<Bound<'py, PyList>> {
        let keys = extract_keys(items)?;
        let inner = Arc::clone(&self.inner);
        let stats = py.detach(move || catch_session_panic("stats", || inner.stats_impl(&keys)))?;
        let out = PyList::empty(py);
        for row in stats {
            let dict = PyDict::new(py);
            dict.set_item("key", row.key)?;
            dict.set_item("count", row.stats.count)?;
            dict.set_item("vmin", row.stats.vmin)?;
            dict.set_item("vmax", row.stats.vmax)?;
            dict.set_item("mean", row.stats.mean)?;
            dict.set_item("first", row.stats.first)?;
            dict.set_item("last", row.stats.last)?;
            // A8：未缓存/未就绪时是占位行（count=0, pending=true），不会少返回。
            dict.set_item("pending", row.pending)?;
            dict.set_item("filtered_count", row.stats.filtered_count)?;
            out.append(dict)?;
        }
        Ok(out)
    }

    /// 配置或关闭单信号异常值剔除（`config=None` 或 `mode="off"` 关闭），返回更新后的统计与有效边界。
    #[pyo3(signature = (key, config=None))]
    pub fn set_signal_filter<'py>(
        &self,
        py: Python<'py>,
        key: &str,
        config: Option<&Bound<'py, PyDict>>,
    ) -> PyResult<Bound<'py, PyDict>> {
        let mut mode = String::from("off");
        let mut min_val: Option<f64> = None;
        let mut max_val: Option<f64> = None;
        let mut threshold: Option<f64> = None;
        if let Some(cfg) = config {
            if let Ok(Some(m)) = cfg.get_item("mode") {
                if !m.is_none() {
                    mode = m.extract::<String>()?;
                }
            }
            if let Ok(Some(v)) = cfg.get_item("min") {
                if !v.is_none() {
                    min_val = Some(v.extract::<f64>()?);
                }
            }
            if let Ok(Some(v)) = cfg.get_item("max") {
                if !v.is_none() {
                    max_val = Some(v.extract::<f64>()?);
                }
            }
            if let Ok(Some(v)) = cfg.get_item("threshold") {
                if !v.is_none() {
                    threshold = Some(v.extract::<f64>()?);
                }
            }
        }
        let key_owned = key.to_string();
        let inner = Arc::clone(&self.inner);
        let (flt, st, pending) = py.detach(move || {
            catch_session_panic("set_signal_filter", || {
                inner.set_signal_filter_impl(&key_owned, &mode, min_val, max_val, threshold)
            })
        })?;
        let out = PyDict::new(py);
        out.set_item("ok", true)?;
        out.set_item("key", key)?;
        out.set_item("pending", pending)?;
        out.set_item(
            "mode",
            flt.as_ref().map(OutlierFilter::mode_str).unwrap_or("off"),
        )?;
        let (lo_opt, hi_opt) = flt
            .as_ref()
            .map(OutlierFilter::bounds_hint)
            .unwrap_or((None, None));
        out.set_item("lo", lo_opt.filter(|v| v.is_finite()))?;
        out.set_item("hi", hi_opt.filter(|v| v.is_finite()))?;
        out.set_item("removed", st.filtered_count)?;
        out.set_item("kept", st.count)?;
        let st_dict = PyDict::new(py);
        st_dict.set_item("key", key)?;
        st_dict.set_item("count", st.count)?;
        st_dict.set_item("vmin", st.vmin)?;
        st_dict.set_item("vmax", st.vmax)?;
        st_dict.set_item("mean", st.mean)?;
        st_dict.set_item("first", st.first)?;
        st_dict.set_item("last", st.last)?;
        st_dict.set_item("pending", pending)?;
        st_dict.set_item("filtered_count", st.filtered_count)?;
        out.set_item("stats", st_dict)?;
        Ok(out)
    }

    /// 返回当前会话已激活的按信号异常值过滤配置。
    pub fn get_signal_filters<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let inner = Arc::clone(&self.inner);
        let snapshot = py.detach(move || inner.lock_state().signal_filters.clone());
        let out = PyDict::new(py);
        for (key, flt) in snapshot {
            let d = PyDict::new(py);
            d.set_item("mode", flt.mode_str())?;
            match flt {
                OutlierFilter::Range { min, max } => {
                    d.set_item("min", min)?;
                    d.set_item("max", max)?;
                }
                OutlierFilter::Mad { k, lo, hi } => {
                    d.set_item("threshold", k)?;
                    d.set_item("lo", if lo.is_finite() { Some(lo) } else { None })?;
                    d.set_item("hi", if hi.is_finite() { Some(hi) } else { None })?;
                }
                OutlierFilter::Spike { threshold } => {
                    d.set_item("threshold", threshold)?;
                }
            }
            out.set_item(key, d)?;
        }
        Ok(out)
    }

    pub fn export_html<'py>(
        &self,
        py: Python<'py>,
        path: &str,
        title: &str,
    ) -> PyResult<Bound<'py, PyDict>> {
        let inner = Arc::clone(&self.inner);
        let bytes = py.detach(move || {
            catch_session_panic("export_html", || export_html_report(&inner, path, title))
        })?;
        let out = PyDict::new(py);
        out.set_item("ok", true)?;
        out.set_item("bytes", bytes)?;
        Ok(out)
    }

    /// 关闭会话：纯内存标记 + 删租约文件；预取线程在下个检查点退出。
    ///
    /// Rust 侧（测试/嵌入）也直接调用它而没有 `Python` 参数，因此这里用
    /// `try_attach` 取 GIL 令牌后**立刻 detach** 再取 state 锁：绝不在持 GIL 时等锁。
    /// v0.11+：添加或更新基于原始样本计算的虚拟信号；若依赖信号尚未进帧缓存，自动后台增量预取并在完成后自动求值。
    pub fn add_computed_signal<'py>(
        &self,
        py: Python<'py>,
        spec_json: &str,
    ) -> PyResult<Bound<'py, PyDict>> {
        enum AddComputedOutcome {
            Ready(Arc<ComputedSignalData>),
            Pending {
                key: String,
                name: String,
                unit: Option<String>,
                missing_keys: Vec<String>,
            },
        }
        let json_owned = spec_json.to_string();
        let inner = Arc::clone(&self.inner);
        let outcome = py.detach(move || {
            catch_session_panic("add_computed_signal", || {
                let spec = computed::parse_computed_spec(&json_owned)?;
                let ref_keys = computed::collect_referenced_keys(&spec);
                if ref_keys.is_empty() {
                    return Err(CoreError::bad_config("计算公式至少需要引用一个输入信号"));
                }

                let mut missing_msgs: BTreeSet<(u32, u32)> = BTreeSet::new();
                let mut missing_mdf: Vec<(u32, String)> = Vec::new();
                let mut missing_keys: Vec<String> = Vec::new();
                let mut waiting_on_computed = false;
                {
                    let mut state = inner.lock_state();
                    if state.closed {
                        return Err(CoreError::bad_config("预览会话已关闭"));
                    }
                    for key in &ref_keys {
                        if key == &spec.key {
                            return Err(CoreError::bad_config(format!(
                                "计算信号 `{key}` 不能递归引用自身"
                            )));
                        }
                        if state.computed.contains_key(key) {
                            continue;
                        }
                        if state.pending_computed.contains_key(key) {
                            waiting_on_computed = true;
                            missing_keys.push(key.clone());
                            continue;
                        }
                        let Some(&idx) = inner.catalog_by_key.get(key.as_str()) else {
                            return Err(CoreError::bad_config(format!(
                                "计算公式引用的信号 `{key}` 不存在于当前 DBC 中"
                            )));
                        };
                        let cat = &inner.catalog[idx];
                        let msg_key = (cat.channel, cat.frame_id);
                        if state
                            .meta
                            .segment_for_signal(cat.channel, cat.frame_id, &cat.signal.name)
                            .is_none()
                            && !state.prefetched_messages.contains(&msg_key)
                        {
                            if inner.messages.contains_key(&msg_key) {
                                missing_msgs.insert(msg_key);
                                if cat.channel == crate::mdf3::MDF_VIRTUAL_CHANNEL {
                                    missing_mdf.push((cat.frame_id, cat.signal.name.clone()));
                                }
                                missing_keys.push(key.clone());
                            } else {
                                return Err(CoreError::bad_config(format!(
                                    "输入信号 `{key}` 所在报文无法加载"
                                )));
                            }
                        }
                    }

                    if !missing_msgs.is_empty() || waiting_on_computed {
                        state.computed.remove(&spec.key);
                        state
                            .pending_computed
                            .insert(spec.key.clone(), json_owned.clone());
                        state.active.insert(spec.key.clone());
                        for mk in &missing_msgs {
                            state.prefetch_queue.insert(*mk);
                        }
                        for mdf_sig in missing_mdf {
                            state.prefetch_mdf_signals.insert(mdf_sig);
                        }
                    }
                }

                if !missing_msgs.is_empty() || waiting_on_computed {
                    if !missing_msgs.is_empty() {
                        start_prefetch(Arc::clone(&inner));
                    }
                    return Ok(AddComputedOutcome::Pending {
                        key: spec.key,
                        name: spec.name,
                        unit: spec.unit.filter(|u| !u.trim().is_empty()),
                        missing_keys,
                    });
                }

                let comp = inner.evaluate_computed_from_json_inner(&json_owned, true)?;
                let mut state = inner.lock_state();
                if state.closed {
                    return Err(CoreError::bad_config("预览会话已关闭"));
                }
                let arc = Arc::new(comp);
                state.pending_computed.remove(&arc.key);
                state.computed.insert(arc.key.clone(), Arc::clone(&arc));
                state.active.insert(arc.key.clone());
                Ok(AddComputedOutcome::Ready(arc))
            })
        })?;
        let out = PyDict::new(py);
        match outcome {
            AddComputedOutcome::Ready(data) => {
                out.set_item("ok", true)?;
                out.set_item("pending", false)?;
                out.set_item("key", &data.key)?;
                out.set_item("name", &data.name)?;
                out.set_item("unit", data.unit.as_deref())?;
                out.set_item("count", data.stats.count)?;
                out.set_item("vmin", data.stats.vmin)?;
                out.set_item("vmax", data.stats.vmax)?;
                out.set_item("mean", data.stats.mean)?;
                out.set_item("first", data.stats.first)?;
                out.set_item("last", data.stats.last)?;
            }
            AddComputedOutcome::Pending {
                key,
                name,
                unit,
                missing_keys,
            } => {
                out.set_item("ok", true)?;
                out.set_item("pending", true)?;
                out.set_item("key", key)?;
                out.set_item("name", name)?;
                out.set_item("unit", unit.as_deref())?;
                out.set_item("count", 0u64)?;
                out.set_item("missing_keys", missing_keys)?;
            }
        }
        Ok(out)
    }

    /// v0.11：预览计算信号统计信息（不注册到会话，供公式编辑器实时校验用）。
    pub fn preview_computed_signal<'py>(
        &self,
        py: Python<'py>,
        spec_json: &str,
    ) -> PyResult<Bound<'py, PyDict>> {
        let json_owned = spec_json.to_string();
        let inner = Arc::clone(&self.inner);
        let data = py.detach(move || {
            catch_session_panic("preview_computed_signal", || {
                inner.evaluate_computed_from_json(&json_owned)
            })
        })?;
        let out = PyDict::new(py);
        out.set_item("ok", true)?;
        out.set_item("count", data.stats.count)?;
        out.set_item("vmin", data.stats.vmin)?;
        out.set_item("vmax", data.stats.vmax)?;
        out.set_item("mean", data.stats.mean)?;
        out.set_item("first", data.stats.first)?;
        out.set_item("last", data.stats.last)?;
        Ok(out)
    }

    /// v0.11：删除已注册的计算信号。
    pub fn remove_computed_signal(&self, py: Python<'_>, key: &str) -> PyResult<bool> {
        let key_owned = key.to_string();
        let inner = Arc::clone(&self.inner);
        let existed = py.detach(move || {
            let mut state = inner.lock_state();
            state.active.remove(&key_owned);
            state.signal_filters.remove(&key_owned);
            let rm_pending = state.pending_computed.remove(&key_owned).is_some();
            let rm_comp = state.computed.remove(&key_owned).is_some();
            rm_comp || rm_pending
        });
        Ok(existed)
    }

    /// Headless AI analysis: compute exact scalar window stats in Rust without transferring raw arrays.
    #[pyo3(signature = (keys, t0=None, t1=None))]
    pub fn window_stats<'py>(
        &self,
        py: Python<'py>,
        keys: Vec<String>,
        t0: Option<f64>,
        t1: Option<f64>,
    ) -> PyResult<Bound<'py, PyList>> {
        let inner = Arc::clone(&self.inner);
        let rows = py.detach(move || inner.window_stats_impl(&keys, t0, t1))?;
        analysis::rows_to_pylist(py, &rows)
    }

    /// Headless AI analysis: scan threshold-duration or state-change events inside Rust.
    #[pyo3(signature = (key, op, threshold=None, min_duration_s=0.0, t0=None, t1=None, max_events=50))]
    #[allow(clippy::too_many_arguments)]
    pub fn find_events<'py>(
        &self,
        py: Python<'py>,
        key: String,
        op: String,
        threshold: Option<f64>,
        min_duration_s: f64,
        t0: Option<f64>,
        t1: Option<f64>,
        max_events: usize,
    ) -> PyResult<Bound<'py, PyDict>> {
        let inner = Arc::clone(&self.inner);
        let result = py.detach(move || {
            inner.find_events_impl(&key, &op, threshold, min_duration_s, t0, t1, max_events)
        })?;
        result.to_pydict(py)
    }

    /// v2.0 AI primitive: return canonical TimeOrigin (`{unix_s, has_wall_clock}`) from CacheMeta.
    pub fn v2_origin<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let (unix_s, has_wall) = self.inner.v2_origin_impl();
        let out = PyDict::new(py);
        out.set_item("unix_s", unix_s)?;
        out.set_item("has_wall_clock", has_wall)?;
        Ok(out)
    }

    /// v2.0 AI primitive: filter precise time segments via declarative AST in Rust.
    pub fn v2_filter<'py>(
        &self,
        py: Python<'py>,
        spec_json: &str,
    ) -> PyResult<Bound<'py, PyDict>> {
        let json_owned = spec_json.to_string();
        let inner = Arc::clone(&self.inner);
        let result = py.detach(move || {
            catch_session_panic("v2_filter", || inner.v2_filter_impl(&json_owned))
        })?;
        result.to_pydict(py)
    }

    /// v2.0 AI primitive: derive one or more named computed signals via v2 AST in Rust.
    pub fn v2_derive<'py>(
        &self,
        py: Python<'py>,
        spec_json: &str,
    ) -> PyResult<Bound<'py, PyList>> {
        let json_owned = spec_json.to_string();
        let inner = Arc::clone(&self.inner);
        let rows = py.detach(move || {
            catch_session_panic("v2_derive", || inner.v2_derive_impl(&json_owned))
        })?;
        v2_ops::derive_results_to_pylist(py, &rows)
    }

    /// v2.0 AI primitive: exact scalar/grouped aggregations on raw/derived samples in Rust.
    pub fn v2_aggregate<'py>(
        &self,
        py: Python<'py>,
        spec_json: &str,
    ) -> PyResult<Bound<'py, PyList>> {
        let json_owned = spec_json.to_string();
        let inner = Arc::clone(&self.inner);
        let rows = py.detach(move || {
            catch_session_panic("v2_aggregate", || inner.v2_aggregate_impl(&json_owned))
        })?;
        v2_analysis::agg_rows_to_pylist(py, &rows)
    }

    /// v2.0 AI primitive: threshold, state_change, and edge event detection in Rust.
    pub fn v2_detect<'py>(
        &self,
        py: Python<'py>,
        spec_json: &str,
    ) -> PyResult<Bound<'py, PyList>> {
        let json_owned = spec_json.to_string();
        let inner = Arc::clone(&self.inner);
        let events = py.detach(move || {
            catch_session_panic("v2_detect", || inner.v2_detect_impl(&json_owned))
        })?;
        v2_analysis::detect_events_to_pylist(py, &events)
    }

    /// v2.0 AI primitive: export exact raw/derived signal subsets as Parquet or CSV via Polars.
    pub fn v2_export_table<'py>(
        &self,
        py: Python<'py>,
        spec_json: &str,
    ) -> PyResult<Bound<'py, PyDict>> {
        let json_owned = spec_json.to_string();
        let inner = Arc::clone(&self.inner);
        let out = py.detach(move || {
            catch_session_panic("v2_export_table", || inner.v2_export_table_impl(&json_owned))
        })?;
        out.to_pydict(py)
    }

    /// Stage C (C1/C2): Load an external Excel/CSV bench source directly into PlotSession in Rust.
    pub fn load_external_source<'py>(
        &self,
        py: Python<'py>,
        spec_json: &str,
    ) -> PyResult<Py<PyAny>> {
        let json_owned = spec_json.to_string();
        let inner = Arc::clone(&self.inner);
        let val = py.detach(move || {
            catch_session_panic("load_external_source", || inner.load_external_source_impl(&json_owned))
        })?;
        v2_external::json_value_to_py(py, &val)
    }

    /// 第5项：把多段（显式确认过的）外部数据按时间拼接后载入会话为一个外部数据源。
    pub fn load_external_merged_source<'py>(
        &self,
        py: Python<'py>,
        spec_json: &str,
    ) -> PyResult<Py<PyAny>> {
        let json_owned = spec_json.to_string();
        let inner = Arc::clone(&self.inner);
        let val = py.detach(move || {
            catch_session_panic("load_external_merged_source", || {
                inner.load_external_merged_source_impl(&json_owned)
            })
        })?;
        v2_external::json_value_to_py(py, &val)
    }

    /// Stage C (C3): Shift an external source's Δt in seconds without re-decoding disk or BLF cache.
    pub fn set_external_offset<'py>(
        &self,
        py: Python<'py>,
        source_id: &str,
        new_offset_s: f64,
    ) -> PyResult<Py<PyAny>> {
        let sid = source_id.to_string();
        let inner = Arc::clone(&self.inner);
        let val = py.detach(move || {
            catch_session_panic("set_external_offset", || {
                inner.set_external_offset_impl(&sid, new_offset_s)
            })
        })?;
        v2_external::json_value_to_py(py, &val)
    }

    /// Stage C (C1): Remove a previously loaded external source from this session.
    pub fn remove_external_source(&self, py: Python<'_>, source_id: &str) -> PyResult<bool> {
        let sid = source_id.to_string();
        let inner = Arc::clone(&self.inner);
        Ok(py.detach(move || {
            catch_session_panic("remove_external_source", || {
                inner.remove_external_source_impl(&sid)
            })
        })?)
    }

    /// Stage C (C3): Suggest candidate Δt offsets by matching slope edges between ref & external signals.
    #[pyo3(signature = (ref_key, ext_key, slope_threshold=10.0, max_candidates=5))]
    pub fn suggest_external_offset<'py>(
        &self,
        py: Python<'py>,
        ref_key: &str,
        ext_key: &str,
        slope_threshold: f64,
        max_candidates: usize,
    ) -> PyResult<Py<PyAny>> {
        let rk = ref_key.to_string();
        let ek = ext_key.to_string();
        let inner = Arc::clone(&self.inner);
        let val = py.detach(move || {
            catch_session_panic("suggest_external_offset", || {
                inner.suggest_external_offset_impl(&rk, &ek, slope_threshold, max_candidates)
            })
        })?;
        v2_external::json_value_to_py(py, &val)
    }

    pub fn close(&self) {
        let inner = Arc::clone(&self.inner);
        let attempted = Python::try_attach(|py| {
            let work = Arc::clone(&inner);
            py.detach(move || work.close_impl())
        });
        if attempted.is_none() {
            inner.close_impl();
        }
    }
}

// ---------------------------------------------------------------------------
// view 输出
// ---------------------------------------------------------------------------

pub(super) struct ViewSeries {
    key: String,
    min: Vec<f64>,
    max: Vec<f64>,
    mean: Vec<f64>,
    left: Option<(f64, f64)>,
    right: Option<(f64, f64)>,
    /// 断档区间（已换算到与 view t 相同的显示坐标）。
    gaps: Vec<(f64, f64)>,
}

pub(super) struct ViewData {
    t: Vec<f64>,
    series: Vec<ViewSeries>,
    truncated: bool,
    t_min_str: Option<String>,
    t_max_str: Option<String>,
    t_axis: Vec<AxisTick>,
}

// ---------------------------------------------------------------------------
// 后台增量预取
// ---------------------------------------------------------------------------

fn start_prefetch(inner: Arc<SessionInner>) {
    let should_start = {
        let mut state = inner.lock_state();
        if state.closed || state.prefetch.busy || state.prefetch_queue.is_empty() {
            false
        } else {
            state.prefetch.busy = true;
            state.prefetch.done = 0;
            state.prefetch.total = state.prefetch_queue.len() as u64;
            state.prefetch.message = "正在预取缺失报文…".to_string();
            true
        }
    };
    if !should_start {
        return;
    }
    let thread_inner = Arc::clone(&inner);
    let spawned = std::thread::Builder::new()
        .name("fblf-prefetch".to_string())
        .spawn(move || prefetch_worker(thread_inner));
    if let Err(err) = spawned {
        let mut state = inner.lock_state();
        state.prefetch.busy = false;
        state.prefetch.message = format!("无法启动后台预取线程：{err}");
        state.warnings.push(format!("无法启动后台预取线程：{err}"));
    }
}

/// RAII 守卫：无论 `prefetch_worker` 正常结束、提前退出还是发生 panic，都确保 `busy` 复位为 `false`。
struct PrefetchBusyGuard(Arc<SessionInner>);

impl Drop for PrefetchBusyGuard {
    fn drop(&mut self) {
        let mut state = self.0.lock_state();
        state.prefetch.busy = false;
    }
}

fn prefetch_worker(inner: Arc<SessionInner>) {
    let _busy_guard = PrefetchBusyGuard(Arc::clone(&inner));
    let outcome = catch_unwind(AssertUnwindSafe(|| prefetch_worker_loop(&inner)));
    if let Err(payload) = outcome {
        let reason = payload
            .downcast_ref::<&str>()
            .copied()
            .or_else(|| payload.downcast_ref::<String>().map(String::as_str))
            .unwrap_or("unknown panic");
        let mut state = inner.lock_state();
        state.prefetch.busy = false;
        let msg = format!("后台预取发生内部异常：{reason}");
        state.prefetch.message = msg.clone();
        state.warnings.push(msg);
    }
}

fn prefetch_worker_loop(inner: &Arc<SessionInner>) {
    loop {
        let batch: Vec<(u32, u32)> = {
            let mut state = inner.lock_state();
            if state.closed {
                state.prefetch.busy = false;
                state.prefetch.message = "已关闭会话".to_string();
                return;
            }
            if state.prefetch_queue.is_empty() {
                state.prefetch.busy = false;
                // 不清空 message：保留「预取完成」/上次消息，外部才能区分「完成」与「没开始」。
                return;
            }
            let batch: Vec<(u32, u32)> = state.prefetch_queue.iter().copied().collect();
            state.prefetch_queue.clear();
            state.prefetch.done = 0;
            state.prefetch.total = batch.len() as u64;
            state.prefetch.message = format!("正在预取 {} 个报文…", batch.len());
            batch
        };

        let active_mdf: HashSet<(u32, String)> = {
            let mut state = inner.lock_state();
            let mut wanted: HashSet<(u32, String)> = state
                .active
                .iter()
                .filter_map(|key| {
                    let signal = &inner.catalog[*inner.catalog_by_key.get(key)?];
                    (signal.channel == crate::mdf3::MDF_VIRTUAL_CHANNEL)
                        .then_some((signal.frame_id, signal.signal.name.clone()))
                })
                .collect();
            let batch_fids: HashSet<u32> = batch
                .iter()
                .filter(|(ch, _)| *ch == crate::mdf3::MDF_VIRTUAL_CHANNEL)
                .map(|(_, fid)| *fid)
                .collect();
            for item in state.prefetch_mdf_signals.iter() {
                if batch_fids.contains(&item.0) {
                    wanted.insert(item.clone());
                }
            }
            state
                .prefetch_mdf_signals
                .retain(|(fid, _)| !batch_fids.contains(fid));
            wanted
        };
        let plans: Vec<MessagePlan> = batch
            .iter()
            .filter_map(|key| {
                let full = inner.messages.get(key)?;
                if full.channel == crate::mdf3::MDF_VIRTUAL_CHANNEL {
                    // MDF 通道组按需仅缓存当前 active 及待求值计算信号请求的信号，避免把 500 路未选信号全落盘
                    let filtered_sigs: Vec<SignalPlan> = full
                        .signals
                        .iter()
                        .filter(|sig| active_mdf.contains(&(full.frame_id, sig.name.clone())))
                        .cloned()
                        .collect();
                    let signals = if filtered_sigs.is_empty() {
                        full.signals.clone()
                    } else {
                        filtered_sigs
                    };
                    Some(MessagePlan {
                        channel: full.channel,
                        frame_id: full.frame_id,
                        name: full.name.clone(),
                        is_fd: full.is_fd,
                        signals,
                    })
                } else {
                    Some((**full).clone())
                }
            })
            .collect();
        let refs: Vec<&MessagePlan> = plans.iter().collect();
        let options = inner.cache_options();
        let progress_inner = Arc::clone(inner);
        let progress = move |payload: Progress| {
            let mut state = progress_inner.lock_state();
            state.prefetch.message = payload.message;
        };
        let total_blf_bytes: u64 = inner
            .blf_paths
            .iter()
            .map(|p| std::fs::metadata(p).map(|m| m.len()).unwrap_or(0))
            .sum();
        inner.prefetch_bytes_done.store(0, Ordering::Relaxed);
        inner
            .prefetch_bytes_total
            .store(total_blf_bytes, Ordering::Relaxed);
        let bytes_inner = Arc::clone(inner);
        let on_bytes = move |delta: u64| {
            bytes_inner
                .prefetch_bytes_done
                .fetch_add(delta, Ordering::Relaxed);
        };
        // 每个块（≈ 50 ms）检查一次 closed：`close()` 后预取立即收手。
        let abort_inner = Arc::clone(inner);
        let abort = move || abort_inner.lock_state().closed;
        let result = frame_cache::prefetch_cache_with_bytes(
            &options,
            &inner.key,
            &refs,
            &progress,
            &on_bytes,
            &abort,
        );

        match result {
            Ok((meta, evicted)) => {
                let jobs: Vec<((u32, u32), Vec<String>)> = {
                    let mut state = inner.lock_state();
                    // 写回 meta 前再查一次 `closed`：关闭后绝不再复活金字塔。
                    if state.closed {
                        state.prefetch.busy = false;
                        state.prefetch.message = "已关闭会话".to_string();
                        return;
                    }
                    // 预取阶段新增的告警（含 LRU 删除说明、DLC 截断说明）并入会话级 warnings。
                    for warning in &meta.warnings {
                        if !state.warnings.contains(warning) {
                            state.warnings.push(warning.clone());
                        }
                    }
                    state.meta = Arc::new(meta);
                    state.evicted_bytes = state.evicted_bytes.saturating_add(evicted);
                    let mut jobs = Vec::new();
                    for message_key in &batch {
                        let wanted: Vec<String> = state
                            .active
                            .iter()
                            .filter(|key| {
                                inner
                                    .catalog_by_key
                                    .get(*key)
                                    .map(|&index| {
                                        let catalog = &inner.catalog[index];
                                        (catalog.channel, catalog.frame_id) == *message_key
                                            && !state.pyramids.contains_key(*key)
                                    })
                                    .unwrap_or(false)
                            })
                            .cloned()
                            .collect();
                        if !wanted.is_empty() {
                            jobs.push((*message_key, wanted));
                        }
                    }
                    jobs
                };

                let built_batches: Vec<
                    (
                        (u32, u32),
                        Vec<String>,
                        Result<(Vec<(String, PyramidEntry)>, Option<CoarseTimeIndex>), CoreError>,
                    ),
                > = if jobs.len() > 1 {
                    jobs.into_par_iter()
                        .map(|(message_key, wanted)| {
                            if inner.lock_state().closed {
                                return (message_key, wanted, Ok((Vec::new(), None)));
                            }
                            let res = inner.build_for_message(message_key, &wanted);
                            (message_key, wanted, res)
                        })
                        .collect()
                } else {
                    jobs.into_iter()
                        .map(|(message_key, wanted)| {
                            if inner.lock_state().closed {
                                return (message_key, wanted, Ok((Vec::new(), None)));
                            }
                            let res = inner.build_for_message(message_key, &wanted);
                            (message_key, wanted, res)
                        })
                        .collect()
                };

                for (message_key, wanted, res) in built_batches {
                    match res {
                        Ok((built, time_index)) => {
                            let protect: BTreeSet<String> = wanted.into_iter().collect();
                            let mut state = inner.lock_state();
                            if state.closed {
                                return;
                            }
                            if let Some(idx) = time_index {
                                state.time_indices.insert(message_key, Arc::new(idx));
                            }
                            for (key, entry) in built {
                                state.insert_pyramid(key, entry, &protect);
                            }
                        }
                        Err(err) => {
                            let mut state = inner.lock_state();
                            state
                                .warnings
                                .push(format!("构建包络金字塔失败：{}", err.message));
                        }
                    }
                }

                {
                    let mut state = inner.lock_state();
                    for mk in &batch {
                        state.prefetched_messages.insert(*mk);
                    }
                }
                // 自动物化依赖已就绪的待求值计算信号（最多 8 轮以支持链式依赖）
                for _pass in 0..8 {
                    let ready_specs: Vec<(String, String)> = {
                        let state = inner.lock_state();
                        if state.closed || state.pending_computed.is_empty() {
                            break;
                        }
                        let mut ready = Vec::new();
                        for (comp_key, spec_json) in &state.pending_computed {
                            let Ok(spec) = computed::parse_computed_spec(spec_json) else {
                                ready.push((comp_key.clone(), spec_json.clone()));
                                continue;
                            };
                            let refs = computed::collect_referenced_keys(&spec);
                            let all_ready = refs.iter().all(|rk| {
                                if state.computed.contains_key(rk) {
                                    return true;
                                }
                                if state.pending_computed.contains_key(rk) {
                                    return false;
                                }
                                inner
                                    .catalog_by_key
                                    .get(rk.as_str())
                                    .map(|&idx| {
                                        let cat = &inner.catalog[idx];
                                        let mk = (cat.channel, cat.frame_id);
                                        state
                                            .meta
                                            .segment_for_signal(
                                                cat.channel,
                                                cat.frame_id,
                                                &cat.signal.name,
                                            )
                                            .is_some()
                                            || state.prefetched_messages.contains(&mk)
                                    })
                                    .unwrap_or(true)
                            });
                            if all_ready {
                                ready.push((comp_key.clone(), spec_json.clone()));
                            }
                        }
                        ready
                    };
                    if ready_specs.is_empty() {
                        break;
                    }
                    for (comp_key, spec_json) in ready_specs {
                        let eval_res = inner.evaluate_computed_from_json_inner(&spec_json, true);
                        let mut state = inner.lock_state();
                        if state.closed {
                            return;
                        }
                        // 仅当 pending_computed 中仍是同一份 spec_json 时落盘（防止并发编辑覆盖新公式）
                        let still_same = state
                            .pending_computed
                            .get(&comp_key)
                            .map(|cur| cur == &spec_json)
                            .unwrap_or(false);
                        if !still_same {
                            continue;
                        }
                        state.pending_computed.remove(&comp_key);
                        match eval_res {
                            Ok(comp) => {
                                let arc = Arc::new(comp);
                                state.computed.insert(arc.key.clone(), arc);
                                state.active.insert(comp_key);
                            }
                            Err(err) => {
                                state.warnings.push(format!(
                                    "后台物化计算信号 `{comp_key}` 失败：{}",
                                    err.message
                                ));
                            }
                        }
                    }
                }

                let mut state = inner.lock_state();
                state.prefetch.done = state.prefetch.done.saturating_add(batch.len() as u64);
                let bt = inner.prefetch_bytes_total.load(Ordering::Relaxed);
                inner.prefetch_bytes_done.store(bt, Ordering::Relaxed);
                state.prefetch.message = if state.prefetch_queue.is_empty() {
                    "预取完成".to_string()
                } else {
                    "继续预取…".to_string()
                };
            }
            Err(err) => {
                let mut state = inner.lock_state();
                state.prefetch.busy = false;
                // `close()` 主动中止不是错误，不写告警。
                if state.closed || err.code == frame_cache::CACHE_ABORTED {
                    state.prefetch.message = "已关闭会话".to_string();
                    return;
                }
                state.prefetch.message = err.to_string();
                state.warnings.push(err.to_string());
                return;
            }
        }
    }
}

// ---------------------------------------------------------------------------
// HTML 报告
// ---------------------------------------------------------------------------

fn export_html_report(
    inner: &Arc<SessionInner>,
    path: &str,
    title: &str,
) -> Result<u64, CoreError> {
    let (time_info, active, files, signal_meta) = {
        let state = inner.lock_state();
        if state.closed {
            return Err(CoreError::bad_config("PlotSession 已关闭"));
        }
        let signal_meta: BTreeMap<String, (String, Option<String>)> = inner
            .catalog
            .iter()
            .map(|signal| {
                (
                    signal.key.clone(),
                    (signal.signal.name.clone(), signal.unit.clone()),
                )
            })
            .collect();
        (
            TimeInfo::from_meta(&state.meta, state.time_format),
            state.active.iter().cloned().collect::<Vec<_>>(),
            state.meta.files.len(),
            signal_meta,
        )
    };
    let stats = inner.stats_impl(&active)?;
    let stats_by_key: BTreeMap<String, SignalStats> = stats
        .iter()
        .map(|row| (row.key.clone(), row.stats))
        .collect();

    // 报告与界面走同一条取数路径：从 view(t_min, t_max, width) 拿抽稀包络，
    // 绝不在这里另算一套桶。先按契约推荐的 width=2000 取；极端多信号导致
    // 超过 8 MiB 时才逐级降宽（仍是 view，不改变口径），保证报告始终可离线打开。
    let mut html = String::new();
    for width in [2000usize, 1200, 600, 300, 150, 75, 32, 8] {
        let view = inner.compute_view(time_info.t_min, time_info.t_max, width)?;
        html = render_html(
            title,
            &time_info,
            files,
            &view,
            &stats,
            &stats_by_key,
            &signal_meta,
        );
        if html.len() <= 8 * 1024 * 1024 {
            return write_html_report(path, &html);
        }
    }
    Err(CoreError::export_failed(format!(
        "HTML 报告超过 8 MiB 上限（当前 {} 字节）",
        html.len()
    )))
}

fn extract_keys(items: &Bound<'_, PyAny>) -> PyResult<Vec<String>> {
    if items.is_none() {
        return Ok(Vec::new());
    }
    if let Ok(text) = items.extract::<String>() {
        return Ok(vec![text]);
    }
    if let Ok(dict) = items.cast::<PyDict>() {
        return Ok(key_from_dict(dict).into_iter().collect());
    }
    let mut keys = Vec::new();
    for item in items.try_iter()? {
        let item = item?;
        if let Ok(text) = item.extract::<String>() {
            keys.push(text);
        } else if let Ok(dict) = item.cast::<PyDict>() {
            if let Some(key) = key_from_dict(dict) {
                keys.push(key);
            }
        }
    }
    Ok(keys)
}

fn key_from_dict(dict: &Bound<'_, PyDict>) -> Option<String> {
    if let Ok(Some(value)) = dict.get_item("key") {
        if let Ok(text) = value.extract::<String>() {
            if !text.is_empty() {
                return Some(text);
            }
        }
    }
    let channel = dict
        .get_item("channel")
        .ok()
        .flatten()
        .and_then(|value| value.extract::<u32>().ok())?;
    let message = dict
        .get_item("message")
        .ok()
        .flatten()
        .and_then(|value| value.extract::<String>().ok())?;
    let signal = dict
        .get_item("signal")
        .ok()
        .flatten()
        .and_then(|value| value.extract::<String>().ok())?;
    Some(format!("ch{channel}/{message}/{signal}"))
}

#[cfg(test)]
impl PlotSession {
    pub(crate) fn add_signals_for_test(&self, keys: &[String]) -> Result<(u64, u64), CoreError> {
        Arc::clone(&self.inner).add_signals_with_arc(keys)
    }

    pub(crate) fn compute_view_for_test(
        &self,
        t0: f64,
        t1: f64,
        width_px: usize,
    ) -> Result<(usize, Option<String>, Option<String>), CoreError> {
        let v = self.inner.compute_view(t0, t1, width_px)?;
        Ok((v.series.len(), v.t_min_str, v.t_max_str))
    }

    #[allow(clippy::too_many_arguments)]
    pub(crate) fn compute_xy_for_test(
        &self,
        x_key: &str,
        y_keys: &[String],
        t0: f64,
        t1: f64,
        align_mode: &str,
        max_points: usize,
        grid_w: usize,
        grid_h: usize,
    ) -> Result<Vec<(String, Vec<f64>, Vec<f64>)>, CoreError> {
        let res = self
            .inner
            .compute_xy_series(x_key, y_keys, t0, t1, align_mode, max_points, grid_w, grid_h)?;
        Ok(res
            .series
            .into_iter()
            .map(|s| (s.key, s.x, s.y))
            .collect())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn flat_level(bucket_size: u64, buckets: usize) -> Level {
        Level {
            bucket_size,
            min: vec![0.0; buckets],
            max: vec![0.0; buckets],
            sum: vec![0.0; buckets],
            count: vec![0; buckets],
        }
    }

    fn pyramid_for(frames: u64) -> SignalPyramid {
        let mut levels = vec![flat_level(10, frames.div_ceil(10) as usize)];
        while levels.last().map(|level| level.len() > 64).unwrap_or(false) {
            let previous = match levels.last() {
                Some(previous) => previous,
                None => break,
            };
            levels.push(flat_level(
                previous.bucket_size.saturating_mul(10),
                previous.len().div_ceil(10),
            ));
        }
        SignalPyramid { levels }
    }

    /// 同一 width 下，窗口越大必须选到越粗的层（bucket_size 单调不减）。
    #[test]
    fn wider_window_chooses_coarser_level() {
        let pyramid = pyramid_for(1_000_000);
        let width = 200usize;
        let mut previous_size = 0u64;
        for (i0, i1) in [(0u64, 9_999u64), (0, 99_999), (0, 999_999)] {
            let (index, _, _, nb) = choose_level(&pyramid, i0, i1, width);
            let size = pyramid.levels[index].bucket_size;
            assert!(nb >= width as u64, "窗口 {i0}..{i1} 桶数 {nb} 应 ≥ {width}");
            assert!(
                size >= previous_size,
                "窗口变大后层必须更粗：{previous_size} -> {size}"
            );
            previous_size = size;
        }
        assert!(previous_size >= 100, "最宽窗口应使用 ≥100 帧/桶的层");
    }

    /// 窗口内桶数不足 width 时退到最粗层，且不会返回空数据。
    #[test]
    fn tiny_window_falls_back_to_coarsest_level() {
        let pyramid = pyramid_for(1_000_000);
        let (index, b0, b1, nb) = choose_level(&pyramid, 500, 600, 2000);
        assert_eq!(index, pyramid.levels.len() - 1);
        assert!(nb >= 1);
        assert!(b1 >= b0);
    }

    #[test]
    fn f32_envelope_never_shrinks_real_extrema() {
        let values = [
            1.234_567_890_123_f64,
            -987_654.321_f64,
            0.1,
            f64::MIN_POSITIVE,
        ];
        for value in values {
            let min = f32_min_cover(value);
            let max = f32_max_cover(value);
            assert!((min as f64) <= value, "min {min} 未覆盖 {value}");
            assert!((max as f64) >= value, "max {max} 未覆盖 {value}");
        }
    }

    // -----------------------------------------------------------------------
    // Fix A5：非有限值（NaN/inf）一律丢，不许混进 sum / mean / 包络
    // -----------------------------------------------------------------------

    #[test]
    fn bucket_merge_rejects_non_finite_samples() {
        let mut agg = BucketAgg::empty();
        agg.merge(f32::NAN, f32::NAN, f64::NAN, 1);
        agg.merge(f32::INFINITY, f32::NEG_INFINITY, f64::INFINITY, 1);
        agg.merge(0.0, 0.0, f64::NEG_INFINITY, 1);
        assert_eq!(agg.count, 0, "非有限样本一律不算有效采样");
        assert!(agg.mean().is_finite(), "mean 不得是 NaN：{}", agg.mean());

        agg.merge(1.0, 2.0, 3.0, 1);
        assert_eq!(agg.count, 1);
        assert_eq!(agg.min, 1.0);
        assert_eq!(agg.max, 2.0);
        assert_eq!(agg.mean(), 3.0);
    }

    /// 写一个经典 CAN 段文件（17 B/帧：`t f64 + dlc u8 + payload[8]`）。
    fn write_classic_segment(dir: &Path, raws: &[u16]) -> CachedMessageMeta {
        let mut bytes = Vec::with_capacity(raws.len() * frame_cache::CLASSIC_STRIDE);
        for (index, raw) in raws.iter().enumerate() {
            let mut record = [0u8; frame_cache::CLASSIC_STRIDE];
            record[0..8].copy_from_slice(&(index as f64).to_le_bytes());
            record[8] = 8;
            record[9..11].copy_from_slice(&raw.to_le_bytes());
            bytes.extend_from_slice(&record);
        }
        std::fs::write(dir.join("ch1_id256.bin"), &bytes).expect("写段文件");
        CachedMessageMeta {
            channel: 1,
            frame_id: 0x100,
            message: "MsgA".to_string(),
            file: "ch1_id256.bin".to_string(),
            stride: frame_cache::CLASSIC_STRIDE as u32,
            frames: raws.len() as u64,
            is_fd: false,
            signal: None,
        }
    }

    fn plan_with_factor(name: &str, factor: f64) -> Arc<SignalPlan> {
        Arc::new(SignalPlan {
            name: name.to_string(),
            start_bit: 0,
            bit_len: 16,
            order: crate::bit_slice::ByteOrder::Intel,
            is_signed: false,
            value_type: crate::bit_slice::SignalValueType::Integer,
            factor,
            offset: 0.0,
            unit: String::new(),
            min: None,
            max: None,
            mux_rule: None,
            enum_values: Vec::new(),
            comment: None,
        })
    }

    /// A5：注入 inf/NaN 序列 → 金字塔 `stats` 只算有效样本，`mean` 不是 NaN，
    /// `view()` 的原始帧兜底路径（`exact_range_multi`）也丢同样的样本。
    #[test]
    fn non_finite_samples_are_dropped_from_pyramid_and_view() {
        let dir = tempfile::tempdir().expect("临时目录");
        let message = write_classic_segment(dir.path(), &[1, 2, 3, 4, 5]);
        let finite = plan_with_factor("Finite", 1.0);
        let infinite = plan_with_factor("Infinite", f64::INFINITY);
        let nan = plan_with_factor("Nan", f64::NAN);
        let signals = vec![
            ("ch1/MsgA/Finite".to_string(), Arc::clone(&finite)),
            ("ch1/MsgA/Infinite".to_string(), Arc::clone(&infinite)),
            ("ch1/MsgA/Nan".to_string(), Arc::clone(&nan)),
        ];

        // ① 金字塔：只统计有效样本。
        let (built, _) = build_pyramids(dir.path(), &message, &signals, false).expect("建金字塔");
        let by_key: BTreeMap<&str, &PyramidEntry> =
            built.iter().map(|(key, entry)| (key.as_str(), entry)).collect();
        let ok = by_key.get("ch1/MsgA/Finite").expect("Finite 必须建成");
        assert_eq!(ok.stats.count, 5);
        assert!(ok.stats.mean.is_finite(), "mean={}", ok.stats.mean);
        assert!((ok.stats.mean - 3.0).abs() < 1e-12);
        assert_eq!(ok.stats.vmin, 1.0);
        assert_eq!(ok.stats.vmax, 5.0);
        for key in ["ch1/MsgA/Infinite", "ch1/MsgA/Nan"] {
            let bad = by_key.get(key).expect("非有限信号也必须建成");
            assert_eq!(bad.stats.count, 0, "{key} 不得计入任何有效样本");
            assert!(bad.stats.mean.is_finite(), "{key} 的 mean 不得是 NaN");
            assert!(bad.stats.vmin.is_finite() && bad.stats.vmax.is_finite());
            for level in &bad.pyramid.levels {
                assert!(level.count.iter().all(|count| *count == 0));
            }
        }

        // ② 原始帧兜底（view 的边界路径）：同一个谓词过滤。
        let path = message.path(dir.path());
        let file = File::open(&path).expect("打开段");
        let mut diag = ViewDiag::default();
        let aggs = exact_range_multi(
            &[&[], &[], &[]],
            &file,
            &message,
            &[finite, infinite, nan],
            0,
            4,
            &mut diag,
        );
        assert_eq!(diag.errors, 0, "这里没有真实错误：{diag:?}");
        assert_eq!(aggs[0].count, 5);
        assert!(aggs[0].mean().is_finite());
        assert!((aggs[0].mean() - 3.0).abs() < 1e-12);
        for agg in &aggs[1..] {
            assert_eq!(agg.count, 0, "非有限样本不得进入桶聚合");
            assert!(agg.mean().is_finite(), "桶 mean 不得是 NaN");
        }
    }

    /// 回归单测（P0）：同报文多信号命中金字塔桶时，每个信号必须读自己的金字塔，绝不互相覆盖。
    #[test]
    fn same_message_multi_signal_pyramids_do_not_overwrite() {
        let dir = tempfile::tempdir().expect("临时目录");
        let n_frames = 200u64;
        let path = dir.path().join("ch1_id512.bin");
        let mut bytes = Vec::with_capacity(n_frames as usize * frame_cache::CLASSIC_STRIDE);
        for idx in 0..n_frames {
            let mut rec = [0u8; frame_cache::CLASSIC_STRIDE];
            rec[0..8].copy_from_slice(&(idx as f64 * 0.01).to_le_bytes());
            rec[8] = 8;
            // SigA (0..16): 0, 10, 20, ...; SigB (16..32): 恒定 5000
            rec[9..11].copy_from_slice(&((idx * 10) as u16).to_le_bytes());
            rec[11..13].copy_from_slice(&5000u16.to_le_bytes());
            bytes.extend_from_slice(&rec);
        }
        std::fs::write(&path, &bytes).expect("写段文件");
        let message = CachedMessageMeta {
            channel: 1,
            frame_id: 512,
            message: "MultiMsg".to_string(),
            file: "ch1_id512.bin".to_string(),
            stride: frame_cache::CLASSIC_STRIDE as u32,
            frames: n_frames,
            is_fd: false,
            signal: None,
        };
        let sig_a = Arc::new(SignalPlan {
            name: "SigA".to_string(),
            start_bit: 0,
            bit_len: 16,
            order: crate::bit_slice::ByteOrder::Intel,
            is_signed: false,
            value_type: crate::bit_slice::SignalValueType::Integer,
            factor: 1.0,
            offset: 0.0,
            unit: String::new(),
            min: None,
            max: None,
            mux_rule: None,
            enum_values: Vec::new(),
            comment: None,
        });
        let sig_b = Arc::new(SignalPlan {
            name: "SigB".to_string(),
            start_bit: 16,
            bit_len: 16,
            order: crate::bit_slice::ByteOrder::Intel,
            is_signed: false,
            value_type: crate::bit_slice::SignalValueType::Integer,
            factor: 1.0,
            offset: 0.0,
            unit: String::new(),
            min: None,
            max: None,
            mux_rule: None,
            enum_values: Vec::new(),
            comment: None,
        });
        let (built, _) = build_pyramids(
            dir.path(),
            &message,
            &[
                ("ch1/M/SigA".to_string(), Arc::clone(&sig_a)),
                ("ch1/M/SigB".to_string(), Arc::clone(&sig_b)),
            ],
            false,
        )
        .expect("构建双信号金字塔");
        let levels_a = &built[0].1.pyramid.levels[..];
        let levels_b = &built[1].1.pyramid.levels[..];
        let file = File::open(&path).expect("打开段");
        let mut diag = ViewDiag::default();
        // 区间 0..99（100 帧，必命中 bucket_size=100 金字塔桶）
        let aggs = exact_range_multi(
            &[levels_a, levels_b],
            &file,
            &message,
            &[sig_a, sig_b],
            0,
            99,
            &mut diag,
        );
        assert_eq!(diag.errors, 0);
        assert_eq!(aggs[0].min, 0.0);
        assert_eq!(aggs[0].max, 990.0);
        assert_eq!(aggs[1].min, 5000.0, "SigB 绝不能被 SigA 覆盖！");
        assert_eq!(aggs[1].max, 5000.0, "SigB 绝不能被 SigA 覆盖！");
        assert!((aggs[1].mean() - 5000.0).abs() < 1e-6);
    }

    // -----------------------------------------------------------------------
    // Fix B2：金字塔内存预算 + LRU 淘汰 + 按需重建（结果不变）
    // -----------------------------------------------------------------------

    /// 写一个 `frames` 条的经典 CAN 段（升序时间戳），payload 随 `seed` 变化。
    fn write_b2_segment(dir: &Path, file: &str, frame_id: u32, frames: u64, seed: u16) -> CachedMessageMeta {
        let mut bytes = Vec::with_capacity(frames as usize * frame_cache::CLASSIC_STRIDE);
        for index in 0..frames {
            let mut record = [0u8; frame_cache::CLASSIC_STRIDE];
            record[0..8].copy_from_slice(&(index as f64 * 0.001).to_le_bytes());
            record[8] = 8;
            let raw = ((index as u16).wrapping_mul(7).wrapping_add(seed.wrapping_mul(13))) % 1000;
            record[9..11].copy_from_slice(&raw.to_le_bytes());
            bytes.extend_from_slice(&record);
        }
        std::fs::write(dir.join(file), &bytes).expect("写段文件");
        CachedMessageMeta {
            channel: 1,
            frame_id,
            message: format!("Msg{frame_id}"),
            file: file.to_string(),
            stride: frame_cache::CLASSIC_STRIDE as u32,
            frames,
            is_fd: false,
            signal: None,
        }
    }

    /// 直接拼一个 `SessionInner`（不起 BLF/预取线程，方便逐字节比较 `view()`）。
    fn b2_session(dir: &Path, metas: Vec<CachedMessageMeta>, keys: &[String]) -> Arc<SessionInner> {
        let t_max = metas
            .iter()
            .map(|meta| meta.frames.saturating_sub(1) as f64 * 0.001)
            .fold(0.0f64, f64::max);
        let meta = Arc::new(CacheMeta {
            format_version: frame_cache::CACHE_FORMAT_VERSION.to_string(),
            key: "b2-key".to_string(),
            dbc_hash: String::new(),
            message_set: metas
                .iter()
                .map(|meta| (meta.channel, meta.frame_id))
                .collect(),
            created_at: 0,
            last_used_at: 0,
            cache_bytes: 0,
            t_min: 0.0,
            t_max,
            abs_min_micros: None,
            abs_max_micros: None,
            files: Vec::new(),
            messages: metas,
            warnings: Vec::new(),
        });
        let mut catalog: Vec<CatalogSignal> = Vec::new();
        for key in keys {
            let parts: Vec<&str> = key.split('/').collect();
            let channel = parts[0].trim_start_matches("ch").parse::<u32>().unwrap_or(1);
            let message = parts[1].to_string();
            let frame_id = 0x100u32 + (message.trim_start_matches("Msg").parse::<u32>().unwrap_or(0));
            catalog.push(CatalogSignal {
                key: key.clone(),
                channel,
                message,
                frame_id,
                unit: None,
                signal: plan_with_factor(parts[2], 1.0),
            });
        }
        let mut catalog_by_key = HashMap::new();
        for (index, signal) in catalog.iter().enumerate() {
            catalog_by_key.insert(signal.key.clone(), index);
        }
        let base_times = SessionState::base_times_from_meta(&meta);
        let state = SessionState {
            meta,
            dir: dir.to_path_buf(),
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
            prefetch_mdf_signals: HashSet::new(),
            prefetched_messages: HashSet::new(),
            warnings: Vec::new(),
            view_errors: 0,
            view_error_first: None,
            signal_filters: HashMap::new(),
            computed: HashMap::new(),
            pending_computed: BTreeMap::new(),
            external_sources: HashMap::new(),
            base_times,
            closed: false,
        };
        Arc::new(SessionInner {
            state: Mutex::new(state),
            cache_dir: dir.to_path_buf(),
            key: "b2-key".to_string(),
            blf_paths: Vec::new(),
            dbc_by_channel: BTreeMap::new(),
            budget_mb: frame_cache::DEFAULT_CACHE_BUDGET_MB,
            catalog,
            catalog_by_key,
            messages: BTreeMap::new(),
            lease: Mutex::new(None),
            last_touch_millis: AtomicU64::new(now_millis()),
            prefetch_bytes_done: AtomicU64::new(0),
            prefetch_bytes_total: AtomicU64::new(0),
        })
    }

    /// B2 自证：超预算 → LRU 淘汰其它信号（不动本次用到的那个）→ 再次需要时按需重建，
    /// 重建后的 `view()` 与未淘汰时**逐值相同**；`info()` 的 `pyramid_bytes` 始终
    /// ≤ `pyramid_budget_bytes`，并在 `warnings` 里写明淘汰/重建。
    #[test]
    fn pyramid_budget_evicts_lru_and_rebuild_keeps_view_identical() {
        const FRAMES: u64 = 200_000;
        let dir = tempfile::tempdir().expect("临时目录");
        let names = ["Msg0", "Msg1", "Msg2", "Msg3"];
        let mut metas = Vec::new();
        let mut keys = Vec::new();
        for (index, name) in names.iter().enumerate() {
            let frame_id = 0x100 + index as u32;
            let file = format!("ch1_id{frame_id}.bin");
            metas.push(write_b2_segment(
                dir.path(),
                &file,
                frame_id,
                FRAMES,
                index as u16,
            ));
            keys.push(format!("ch1/{name}/Sig"));
        }
        let inner = b2_session(dir.path(), metas, &keys);
        let t_max = (FRAMES - 1) as f64 * 0.001;

        // ① 只激活 1 个信号：拿到“从未淘汰”的基准 view，并确认 4 个信号一定超预算。
        inner.lock_state().active.insert(keys[0].clone());
        let reference = inner.compute_view(0.0, t_max, 400).expect("基准 view");
        assert!(!reference.series.is_empty(), "基准 view 必须有数据");
        assert!(!reference.truncated, "基准 view 不得为 truncated");
        let single_bytes = inner.lock_state().pyramid_bytes;
        assert!(single_bytes > 0, "单位信号金字塔必须占用字节");
        assert!(
            single_bytes < PYRAMID_BUDGET_LIMIT,
            "单个信号 {single_bytes} 必须装得下预算 {PYRAMID_BUDGET_LIMIT}"
        );
        assert!(
            single_bytes.saturating_mul(names.len() as u64) > PYRAMID_BUDGET_LIMIT,
            "{} 个信号必须超预算（{single_bytes} B × {} > {PYRAMID_BUDGET_LIMIT}）",
            names.len(),
            names.len()
        );

        // ② 全部激活，逐个 stats：每次只保护自己 → 累计必超预算 → LRU 淘汰其它信号。
        {
            let mut state = inner.lock_state();
            for key in &keys {
                state.active.insert(key.clone());
            }
        }
        for key in &keys {
            let rows = inner
                .stats_impl(std::slice::from_ref(key))
                .expect("stats 必须成功");
            assert_eq!(rows.len(), 1);
            assert_eq!(rows[0].stats.count, FRAMES, "{key} 必须统计到全部帧");
            let snapshot = inner.info_snapshot();
            assert!(
                snapshot.pyramid_bytes <= snapshot.pyramid_budget_bytes,
                "常驻金字塔 {} B 超预算 {} B",
                snapshot.pyramid_bytes,
                snapshot.pyramid_budget_bytes
            );
        }
        let (evictions, evicted_bytes, resident) = {
            let state = inner.lock_state();
            let actual: u64 = state
                .pyramids
                .values()
                .map(|entry| entry.pyramid.bytes() as u64)
                .sum();
            assert_eq!(
                state.pyramid_bytes, actual,
                "pyramid_bytes 账本必须与常驻金字塔一致"
            );
            assert!(state.pyramid_evictions > 0, "必须真的发生过淘汰");
            assert!(state.pyramid_evicted_bytes > 0);
            (
                state.pyramid_evictions,
                state.pyramid_evicted_bytes,
                state.pyramids.contains_key(&keys[0]),
            )
        };
        // 第一个信号是最老的 LRU，必须被淘汰。
        assert!(!resident, "最老的信号应被 LRU 淘汰：{keys:?}");
        let info = inner.info_snapshot();
        assert_eq!(info.pyramid_budget_bytes, PYRAMID_BUDGET_LIMIT);
        assert!(
            info.warnings.iter().any(|line| line.contains("LRU 已淘汰")),
            "warnings 必须写清淘汰：{:?}",
            info.warnings
        );

        // ③ 再次需要被淘汰的信号：按需重建 → view 与基准逐值相同。
        {
            let mut state = inner.lock_state();
            state.active.retain(|key| key == &keys[0]);
        }
        let rebuilt_view = inner.compute_view(0.0, t_max, 400).expect("重建后 view");
        let rebuilds = inner.lock_state().pyramid_rebuilds;
        assert!(rebuilds > 0, "淘汰后必须按需重建");
        assert!(!rebuilt_view.truncated, "重建后不得 truncated");
        assert_eq!(rebuilt_view.t.len(), reference.t.len());
        for (index, value) in rebuilt_view.t.iter().enumerate() {
            assert_eq!(
                value.to_bits(),
                reference.t[index].to_bits(),
                "t[{index}] 必须与未淘汰时一致"
            );
        }
        assert_eq!(rebuilt_view.series.len(), reference.series.len());
        for (after, before) in rebuilt_view.series.iter().zip(&reference.series) {
            assert_eq!(after.key, before.key);
            assert_eq!(after.min.len(), before.min.len());
            for index in 0..before.min.len() {
                assert_eq!(
                    after.min[index].to_bits(),
                    before.min[index].to_bits(),
                    "{} min[{index}] 重建后必须逐值相同",
                    before.key
                );
                assert_eq!(
                    after.max[index].to_bits(),
                    before.max[index].to_bits(),
                    "{} max[{index}] 重建后必须逐值相同",
                    before.key
                );
                assert_eq!(
                    after.mean[index].to_bits(),
                    before.mean[index].to_bits(),
                    "{} mean[{index}] 重建后必须逐值相同",
                    before.key
                );
            }
        }
        let final_info = inner.info_snapshot();
        assert!(
            final_info
                .warnings
                .iter()
                .any(|line| line.contains("按需重建") && line.contains("次")),
            "warnings 必须写清重建次数：{:?}",
            final_info.warnings
        );
        println!(
            "FIXB_B2 budget={PYRAMID_BUDGET_LIMIT}B single={single_bytes}B evictions={evictions} evicted_bytes={evicted_bytes} rebuilds={rebuilds} pyramid_bytes={}B",
            final_info.pyramid_bytes
        );
    }

    /// 回归：放大到相邻两个采样点之间的空白时间窗口（窗内 0 帧）时，仍必须返回该信号
    /// 以及紧邻左/右边界锚点 `(t, v)`，否则前端连线会在放大时整条消失。
    #[test]
    fn zoom_between_samples_emits_boundary_anchors() {
        let dir = tempfile::tempdir().expect("临时目录");
        let meta = write_b2_segment(dir.path(), "ch1_id256.bin", 0x100, 10, 0);
        let key = "ch1/Msg0/Sig".to_string();
        let inner = b2_session(dir.path(), vec![meta], std::slice::from_ref(&key));
        inner.lock_state().active.insert(key.clone());

        // 1) 窗内 0 帧：t ∈ [0.0022, 0.0028]，严格落在帧 2 (t=0.002) 与帧 3 (t=0.003) 之间
        let between = inner
            .compute_view(0.0022, 0.0028, 200)
            .expect("窗内 0 帧 view 不应失败");
        assert_eq!(between.series.len(), 1, "窗内 0 帧时不得丢弃信号");
        let s = &between.series[0];
        assert_eq!(s.key, key);
        assert!(
            s.min.iter().all(|v| v.is_nan()),
            "窗内 0 帧时桶内应全为 NaN"
        );
        let (lt, lv) = s.left.expect("必须提供左边界锚点");
        let (rt, rv) = s.right.expect("必须提供右边界锚点");
        assert!((lt - 0.002).abs() < 1e-9, "左锚点时间应为 0.002，实际 {lt}");
        assert!((rt - 0.003).abs() < 1e-9, "右锚点时间应为 0.003，实际 {rt}");
        assert!(lv.is_finite() && rv.is_finite(), "锚点数值必须有限");

        // 2) 窗内恰好 1 帧：t ∈ [0.0015, 0.0025]，包含帧 2，且左右锚点分别为帧 1 与帧 3
        let single = inner
            .compute_view(0.0015, 0.0025, 200)
            .expect("窗内 1 帧 view 不应失败");
        assert_eq!(single.series.len(), 1);
        let s1 = &single.series[0];
        assert!(s1.min.iter().any(|v| v.is_finite()), "窗内应含有效采样桶");
        let (lt1, _) = s1.left.expect("窗内 1 帧也必须提供左边界锚点");
        let (rt1, _) = s1.right.expect("窗内 1 帧也必须提供右边界锚点");
        assert!((lt1 - 0.001).abs() < 1e-9, "左锚点应为 0.001，实际 {lt1}");
        assert!((rt1 - 0.003).abs() < 1e-9, "右锚点应为 0.003，实际 {rt1}");
    }

    /// X-Y 自定义信号轴测试：验证 ZOH / 线性插值对齐与二维栅格抽稀上限。
    #[test]
    fn compute_xy_series_aligns_and_decimates() {
        let dir = tempfile::tempdir().expect("临时目录");
        let meta_x = write_b2_segment(dir.path(), "ch1_id256.bin", 0x100, 1000, 0);
        let meta_y = write_b2_segment(dir.path(), "ch1_id257.bin", 0x101, 1000, 1);
        let kx = "ch1/Msg0/Sig".to_string();
        let ky = "ch1/Msg1/Sig".to_string();
        let inner = b2_session(dir.path(), vec![meta_x, meta_y], &[kx.clone(), ky.clone()]);

        let zoh = inner
            .compute_xy_series(&kx, std::slice::from_ref(&ky), 0.0, 1.0, "zoh", 200, 120, 80)
            .expect("ZOH xy_series 不应失败");
        assert!(!zoh.truncated);
        assert_eq!(zoh.series.len(), 1);
        let s = &zoh.series[0];
        assert_eq!(s.key, ky);
        assert_eq!(s.raw_count, 1000);
        assert!(s.x.len() <= 200 && s.x.len() == s.y.len() && s.x.len() == s.t.len());
        assert!(zoh.x_min.is_finite() && zoh.x_max >= zoh.x_min);
        assert!(s.y_min.is_finite() && s.y_max >= s.y_min);

        let lin = inner
            .compute_xy_series(&kx, std::slice::from_ref(&ky), 0.1, 0.5, "linear", 2000, 400, 300)
            .expect("linear xy_series 不应失败");
        assert_eq!(lin.series.len(), 1);
        assert!(lin.series[0].raw_count > 300 && lin.series[0].raw_count <= 405);
    }

    /// 按信号异常值剔除测试：验证区间（range）、尖峰（spike，保留真实阶跃）、离群（mad）在统计、金字塔与原始帧兜底中的一致性。
    #[test]
    fn outlier_filter_range_spike_and_mad_in_session() {
        let dir = tempfile::tempdir().expect("临时目录");
        // 构造 60 帧：0..29 正常值 25.0（第 10 帧插 65535 尖峰，第 20 帧插 0 跌落），30..59 真实阶跃至 80.0（第 45 帧插 65535 尖峰）
        let n_frames = 60u64;
        let path = dir.path().join("ch1_id256.bin");
        let mut bytes = Vec::with_capacity(n_frames as usize * frame_cache::CLASSIC_STRIDE);
        for idx in 0..n_frames {
            let mut rec = [0u8; frame_cache::CLASSIC_STRIDE];
            rec[0..8].copy_from_slice(&(idx as f64 * 0.01).to_le_bytes());
            rec[8] = 8;
            let raw: u16 = match idx {
                10 | 45 => 65535,
                20 => 0,
                0..=29 => 25,
                _ => 80,
            };
            rec[9..11].copy_from_slice(&raw.to_le_bytes());
            bytes.extend_from_slice(&rec);
        }
        std::fs::write(&path, &bytes).expect("写段文件");
        let meta_seg = CachedMessageMeta {
            channel: 1,
            frame_id: 0x100,
            message: "Msg0".to_string(),
            file: "ch1_id256.bin".to_string(),
            stride: frame_cache::CLASSIC_STRIDE as u32,
            frames: n_frames,
            is_fd: false,
            signal: None,
        };
        let key = "ch1/Msg0/Sig".to_string();
        let inner = b2_session(dir.path(), vec![meta_seg], std::slice::from_ref(&key));
        {
            let mut st = inner.lock_state();
            st.active.insert(key.clone());
        }

        // 1) Range [10, 100]：剔除 3 个异常点（65535×2 + 0×1），保留 57 点，范围 [25, 80]
        let (flt, st_range, pending) = inner
            .set_signal_filter_impl(&key, "range", Some(10.0), Some(100.0), None)
            .expect("range 过滤不应失败");
        assert!(!pending);
        assert!(matches!(flt, Some(OutlierFilter::Range { .. })));
        assert_eq!(st_range.filtered_count, 3);
        assert_eq!(st_range.count, 57);
        assert!((st_range.vmin - 25.0).abs() < 1e-9);
        assert!((st_range.vmax - 80.0).abs() < 1e-9);
        let view_r = inner.compute_view(0.0, 0.6, 40).expect("range view");
        assert!(view_r.series[0].max.iter().all(|v| !v.is_finite() || *v <= 80.5));
        assert!(view_r.series[0].min.iter().all(|v| !v.is_finite() || *v >= 24.5));

        // 2) Spike (Δy = 20)：剔除 3 个孤立尖峰/跌落，但必须 100% 保留第 30 帧 25→80 真实阶跃！
        let (flt_s, st_spike, _) = inner
            .set_signal_filter_impl(&key, "spike", None, None, Some(20.0))
            .expect("spike 过滤不应失败");
        assert!(matches!(flt_s, Some(OutlierFilter::Spike { .. })));
        assert_eq!(st_spike.filtered_count, 3);
        assert_eq!(st_spike.count, 57);
        assert!((st_spike.vmin - 25.0).abs() < 1e-9);
        assert!((st_spike.vmax - 80.0).abs() < 1e-9);
        // 深度缩放进第 10 帧附近（走原始帧兜底 exact_range_multi_filtered），依然不得出现 65535
        let view_zoom = inner.compute_view(0.08, 0.13, 200).expect("spike zoom view");
        assert!(view_zoom.series[0].max.iter().all(|v| !v.is_finite() || *v <= 30.0));

        // 3) MAD (k = 3.5)：自动识别并剔除 65535 极端离群点
        let (flt_m, st_mad, _) = inner
            .set_signal_filter_impl(&key, "mad", None, None, Some(3.5))
            .expect("mad 过滤不应失败");
        assert!(matches!(flt_m, Some(OutlierFilter::Mad { .. })));
        assert!(st_mad.filtered_count >= 2, "应剔除至少两个 65535 离群点");
        assert!(st_mad.vmax <= 100.0, "离群剔除后 vmax 应回落至正常范围，实际 {}", st_mad.vmax);

        // 4) 关闭过滤：100% 恢复原始 60 帧与 vmax = 65535
        let (flt_off, st_off, _) = inner
            .set_signal_filter_impl(&key, "off", None, None, None)
            .expect("关闭过滤不应失败");
        assert!(flt_off.is_none());
        assert_eq!(st_off.filtered_count, 0);
        assert_eq!(st_off.count, 60);
        assert!((st_off.vmax - 65535.0).abs() < 1e-9);
    }

    #[test]
    fn computed_signal_raw_eval_view_stats_and_xy_in_session() {
        let dir = tempfile::tempdir().expect("tempdir");
        // write_b2_segment 写入 raw = (i * 7 + seed * 13) % 1000；
        // 取 frames = 50、seed_a = 10（偏移 130）、seed_b = 5（偏移 65），均不发生 %1000 回绕，故 A - B 恒等于 65.0。
        let seg_a = write_b2_segment(dir.path(), "ch1_id256.bin", 0x100, 50, 10);
        let seg_b = write_b2_segment(dir.path(), "ch1_id257.bin", 0x101, 50, 5);
        let key_a = "ch1/Msg0/Sig".to_string();
        let key_b = "ch1/Msg1/Sig".to_string();
        let inner = b2_session(dir.path(), vec![seg_a, seg_b], &[key_a.clone(), key_b.clone()]);

        let spec_json = serde_json::json!({
            "key": "calc/delta",
            "name": "Delta",
            "unit": "degC",
            "expr_text": "A - B",
            "align": { "mode": "union" },
            "ast": {
                "op": "binary",
                "fn_name": "sub",
                "left": { "op": "var", "key": key_a },
                "right": { "op": "var", "key": key_b }
            }
        })
        .to_string();
        let comp = inner
            .evaluate_computed_from_json(&spec_json)
            .expect("计算信号求值不应失败");
        assert_eq!(comp.stats.count, 50);
        assert!((comp.stats.vmin - 65.0).abs() < 1e-6);
        assert!((comp.stats.vmax - 65.0).abs() < 1e-6);
        assert!((comp.stats.mean - 65.0).abs() < 1e-6);

        {
            let mut st = inner.lock_state();
            st.computed.insert(comp.key.clone(), Arc::new(comp));
            st.active.insert("calc/delta".to_string());
        }
        let view = inner.compute_view(0.0, 0.06, 50).expect("计算信号 view");
        assert_eq!(view.series.len(), 1);
        assert_eq!(view.series[0].key, "calc/delta");
        assert!(view.series[0]
            .mean
            .iter()
            .filter(|v| v.is_finite())
            .all(|v| (*v - 65.0).abs() < 1e-5));

        let stats = inner
            .stats_impl(&["calc/delta".to_string()])
            .expect("计算信号 stats");
        assert_eq!(stats.len(), 1);
        assert!(!stats[0].pending);
        assert_eq!(stats[0].stats.count, 50);

        let xy = inner
            .compute_xy_series(&key_a, &["calc/delta".to_string()], 0.0, 0.06, "zoh", 500, 400, 300)
            .expect("计算信号 X-Y");
        assert_eq!(xy.series.len(), 1);
        assert!(!xy.series[0].y.is_empty());
        assert!(xy.series[0].y.iter().all(|v| (*v - 65.0).abs() < 1e-5));
    }
}
