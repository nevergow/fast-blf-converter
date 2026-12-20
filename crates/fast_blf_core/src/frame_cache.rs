//! Step 17：磁盘帧缓存（一报文一文件、固定 stride、`read_at` 随机访问）。
//!
//! 布局（契约 `docs/INTERFACE.md` §1.4）：
//!
//! ```text
//! <cache_dir>/<key>/meta.json
//! <cache_dir>/<key>/ch{channel}_id{id}.bin
//! ```
//!
//! * 经典 CAN 记录 stride = **17**：`t f64(0..8) + dlc u8(8) + payload[8](9..17)`；
//! * CAN FD 记录 stride = **73**：`t f64(0..8) + dlc u8(8) + payload[64](9..73)`。
//!
//! 文件按时间升序写入；只有在检测到跨文件时间戳回退时才做一次内存排序（常规路径是单遍流式）。
//! 随机读取统一走 [`read_at_exact`]（Unix `FileExt::read_at` / Windows `FileExt::seek_read`），
//! 不引入 mmap 或任何新依赖。

use std::collections::{BTreeMap, BTreeSet};
use std::fs::{File, OpenOptions};
use std::io::{BufReader, BufWriter, ErrorKind, Read, Seek, SeekFrom, Write};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use rayon::prelude::*;
use serde::{Deserialize, Serialize};

use crate::decoder::{decode_signal_bytes_opt, read_file_timing, MessagePlan, Progress, SignalPlan};
use crate::error::{CoreError, BLF_OPEN, DISK_FULL};
use crate::fast_blf;

/// 缓存格式版本；任何编码变化都必须递增，旧目录自然失效。
pub const CACHE_FORMAT_VERSION: &str = "fblf-frame-cache-v1";
/// 预算超限错误码（§1.4 明确要求；§4 稳定清单尚未收录，故在本模块集中定义一次）。
pub const CACHE_BUDGET_EXCEEDED: &str = "CACHE_BUDGET_EXCEEDED";
/// 默认缓存预算（MiB）。
pub const DEFAULT_CACHE_BUDGET_MB: u64 = 200;
/// 预算下界（MiB）。
pub const MIN_CACHE_BUDGET_MB: u64 = 32;
/// 预算上界（MiB）。
pub const MAX_CACHE_BUDGET_MB: u64 = 8192;
/// 经典 CAN 记录长度。
pub const CLASSIC_STRIDE: usize = 17;
/// CAN FD 记录长度。
pub const FD_STRIDE: usize = 73;
/// 标量物理值（INCA `.dat` / MDF 3.x）记录长度：`t f64(0..8) + val f64(8..16)`。
pub const SCALAR_F64_STRIDE: usize = 16;

const MIB: u64 = 1024 * 1024;
const PAYLOAD_CLASSIC: usize = 8;
const PAYLOAD_FD: usize = 64;

/// key 目录互斥锁文件名（`create_new(true)` 语义，跨平台、零依赖）。
const KEY_LOCK_FILE: &str = ".lock";
/// 会话租约文件前缀：`.inuse-<pid>-<nonce>`。
const LEASE_PREFIX: &str = ".inuse-";
/// 抢 key 锁的最长等待时间。
const KEY_LOCK_TIMEOUT: Duration = Duration::from_secs(20);
/// 抢锁失败后的退避间隔。
const KEY_LOCK_RETRY: Duration = Duration::from_millis(5);
/// 锁文件年龄超过该值即视为残留（进程被 kill 等），可直接抢占。
const KEY_LOCK_STALE: Duration = Duration::from_secs(30 * 60);
/// `view()` 刷新 `last_used_at` 的节流窗口（60 s）。
pub const TOUCH_INTERVAL_MILLIS: u64 = 60 * 1000;
/// `last_used_at` 落在该窗口内的 key 不参与 LRU（10 分钟）。
pub const RECENT_USE_WINDOW_MILLIS: u64 = 10 * 60 * 1000;
/// 抢 key 锁超时的内部错误码（不进 §4 稳定清单，只用于诊断；与
/// [`CACHE_BUDGET_EXCEEDED`] 同样是本模块内定义的一次性常量）。
pub const CACHE_LOCK_TIMEOUT: &str = "CACHE_LOCK_TIMEOUT";
/// 预取被 `close()` 中止（不算失败，调用方不得当告警上报）。
pub const CACHE_ABORTED: &str = "CACHE_ABORTED";
/// 段排序（时间戳回退时才走的外部排序）的单块内存预算：64 MiB。
///
/// 排序峰值内存 ≈ 该常量（一块 `RawRecord` ≈ 88 B）；帧数再多也只多花磁盘。
pub const SORT_CHUNK_BYTES: usize = 64 * 1024 * 1024;
/// k 路归并的最大扇入：超出时先做多轮归并，避免瞬时打开上千个 fd。
const SORT_MERGE_FANIN: usize = 64;

/// 一个输入文件的稳定身份：绝对路径 + size + mtime（缓存 key 的组成部分）。
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct SourceFileMeta {
    pub path: String,
    pub size: u64,
    pub mtime_secs: u64,
    pub mtime_nanos: u32,
}

/// 一个报文的缓存段描述（`meta.json` 的 `messages[]`）。
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct CachedMessageMeta {
    /// 1-based 通道号。
    pub channel: u32,
    /// 归一化 raw id（扩展帧含 `1<<31`）。
    pub frame_id: u32,
    /// DBC 报文名。
    pub message: String,
    /// 相对缓存目录的文件名。
    pub file: String,
    /// 16（标量 f64）、17（经典 CAN）或 73（CAN FD）。
    pub stride: u32,
    /// 记录条数。
    pub frames: u64,
    /// 该段是否按 FD 编码。
    pub is_fd: bool,
    /// 按信号独立缓存时的信号名（INCA/MDF 标量段为 `Some(sig_name)`，CAN 报文段为 `None`）。
    #[serde(default)]
    pub signal: Option<String>,
}

/// `meta.json`：版本、文件清单、DBC 哈希、已存在段清单、时间范围、生成时间、总字节。
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct CacheMeta {
    pub format_version: String,
    pub key: String,
    /// DBC 内容指纹（sha256 十六进制）；与 key 里的同一份指纹一致。
    #[serde(default)]
    pub dbc_hash: String,
    /// 已存在段 `(channel, frame_id)` 的派生清单（排序、去重）；不参与 key 计算。
    #[serde(default)]
    pub message_set: Vec<(u32, u32)>,
    /// Unix 毫秒；LRU 按它从旧到新删。
    pub created_at: u64,
    /// Unix 毫秒；最近一次被 `open` / `view` 使用的时间。
    ///
    /// LRU **不会**删除该时间在 [`RECENT_USE_WINDOW_MILLIS`] 内的 key，
    /// 避免把用户正在看的旧 key 立刻删掉。旧版本 meta 没有该字段 → 0（可被回收）。
    #[serde(default)]
    pub last_used_at: u64,
    /// 整个 `<key>/` 目录的字节数（含 meta.json）。
    pub cache_bytes: u64,
    pub t_min: f64,
    pub t_max: f64,
    pub abs_min_micros: Option<i64>,
    pub abs_max_micros: Option<i64>,
    pub files: Vec<SourceFileMeta>,
    pub messages: Vec<CachedMessageMeta>,
    pub warnings: Vec<String>,
}

impl CacheMeta {
    /// 按 `(channel, frame_id)` 查报文段（CAN 报文整段优先）。
    pub fn message(&self, channel: u32, frame_id: u32) -> Option<&CachedMessageMeta> {
        self.messages
            .iter()
            .find(|message| {
                message.channel == channel
                    && message.frame_id == frame_id
                    && message.signal.is_none()
            })
            .or_else(|| {
                self.messages
                    .iter()
                    .find(|message| message.channel == channel && message.frame_id == frame_id)
            })
    }

    /// 按 `(channel, frame_id, signal)` 查对应缓存段：优先匹配按信号独立缓存的标量段，
    /// 否则回退到 CAN 报文整段。
    pub fn segment_for_signal(
        &self,
        channel: u32,
        frame_id: u32,
        signal: &str,
    ) -> Option<&CachedMessageMeta> {
        self.messages
            .iter()
            .find(|m| {
                m.channel == channel
                    && m.frame_id == frame_id
                    && m.signal.as_deref() == Some(signal)
            })
            .or_else(|| {
                self.messages.iter().find(|m| {
                    m.channel == channel && m.frame_id == frame_id && m.signal.is_none()
                })
            })
    }

    /// 缓存里是否已有该信号可用段。
    pub fn has_signal(&self, channel: u32, frame_id: u32, signal: &str) -> bool {
        self.segment_for_signal(channel, frame_id, signal).is_some()
    }

    /// 缓存里是否已有该报文的数据文件。
    pub fn has_message(&self, channel: u32, frame_id: u32) -> bool {
        self.messages
            .iter()
            .any(|message| message.channel == channel && message.frame_id == frame_id)
    }

    /// 判断 `MessagePlan` 是否有任何尚未缓存的段（CAN 看整报文，MDF 看所选信号集合）。
    pub fn message_needs_cache(&self, message: &MessagePlan) -> bool {
        if message.channel == crate::mdf3::MDF_VIRTUAL_CHANNEL {
            message
                .signals
                .iter()
                .any(|sig| !self.has_signal(message.channel, message.frame_id, &sig.name))
        } else {
            !self.has_message(message.channel, message.frame_id)
        }
    }
}

/// 缓存段的绝对路径。
impl CachedMessageMeta {
    pub fn path(&self, cache_dir: &Path) -> PathBuf {
        cache_dir.join(&self.file)
    }

    /// 记录条数（以文件大小与 stride 复核，防止 meta 与文件不一致）。
    pub fn actual_frames(&self, cache_dir: &Path) -> u64 {
        std::fs::metadata(self.path(cache_dir))
            .map(|meta| meta.len() / self.stride as u64)
            .unwrap_or(0)
    }
}

/// 一条从缓存读出的原始记录。
#[derive(Debug, Clone, PartialEq)]
pub struct CachedRecord {
    pub timestamp: f64,
    pub dlc: u8,
    /// 前 `data_len` 字节是真实 payload，其余为 0。
    pub payload: [u8; PAYLOAD_FD],
    /// 8（经典 CAN）或 64（CAN FD）。
    pub data_len: usize,
}

/// 建缓存/预取需要的输入。
pub struct CacheOptions<'a> {
    pub blf_paths: &'a [PathBuf],
    pub dbc_by_channel: &'a BTreeMap<u32, PathBuf>,
    pub cache_dir: &'a Path,
    pub budget_mb: u64,
}

/// `open_cache` 的结果。
#[derive(Debug, Clone)]
pub struct CacheOpen {
    pub dir: PathBuf,
    pub meta: CacheMeta,
    /// 本次 `selected` 需要的段是否全部已存在（true 时不读 BLF、不建段）。
    pub cache_hit: bool,
    /// 本次打开因目录超预算而 LRU 删除的其它 key 字节数。
    pub evicted_bytes: u64,
    /// 本次 `selected` 需要、但当前 key 目录里尚不存在的报文 `(channel, frame_id)`。
    /// 调用方必须把它们转后台预取，**不得**在 `open` 里同步建段。
    pub missing: Vec<(u32, u32)>,
}

/// 校验 `cache_budget_mb`；越界按 §4 的稳定错误码 `BAD_CONFIG` 返回
///（§1.4 原文写作 `CONFIG_INVALID`，与 §4 的稳定清单冲突，已在交付说明中记录）。
pub fn validate_budget(budget_mb: u64) -> Result<(), CoreError> {
    if (MIN_CACHE_BUDGET_MB..=MAX_CACHE_BUDGET_MB).contains(&budget_mb) {
        Ok(())
    } else {
        Err(CoreError::bad_config(format!(
            "config 字段 `cache_budget_mb` 越界：{budget_mb}（允许 {MIN_CACHE_BUDGET_MB}..={MAX_CACHE_BUDGET_MB}）"
        )))
    }
}

/// 渐进式流式预览：需要边建缓存边实时抽稀回传的信号描述（仅限首屏可见信号，≤12 条）。
#[derive(Clone)]
pub struct StreamingSignalSpec {
    pub key: String,
    pub channel: u32,
    pub frame_id: u32,
    pub message: String,
    pub unit: String,
    pub signal: Arc<SignalPlan>,
}

/// 渐进式流式预览单条曲线快照（≤800 桶，O(1) 内存，支持提前渲染已加载区间）。
#[derive(Debug, Clone)]
pub struct StreamingSeriesSnapshot {
    pub key: String,
    pub channel: u32,
    pub frame_id: u32,
    pub message: String,
    pub signal: String,
    pub(crate) enum_signal: Option<Arc<SignalPlan>>,
    pub unit: String,
    pub t: Vec<f64>,
    pub min: Vec<f64>,
    pub max: Vec<f64>,
    pub mean: Vec<f64>,
}

/// 渐进式流式预览整体快照。
#[derive(Debug, Clone)]
pub struct PartialPreviewSnapshot {
    pub t_min: f64,
    pub t_max: f64,
    pub abs_min_micros: Option<i64>,
    pub series: Vec<StreamingSeriesSnapshot>,
}

/// 同时保持打开的段写句柄上限：macOS/Linux 受限于默认 256 FD，Windows Win32 句柄上限极高可放宽至 512。
#[cfg(windows)]
const MAX_OPEN_WRITERS: usize = 512;
#[cfg(not(windows))]
const MAX_OPEN_WRITERS: usize = 128;

/// 主线程段写盘聚合阈值：把数百个容器的零散小块合并成大块连续 `write_all`，
/// 避免勾选数百报文时频繁触发 Windows NTFS `CreateFile`/`CloseHandle` 与杀软扫描抖动。
const WRITE_COALESCE_BYTES: usize = 16 * 1024 * 1024;

/// 打开（命中）或建立帧缓存。
///
/// 语义（契约 §1.4）：
/// * key 只由数据源（BLF 路径/size/mtime + DBC 内容）决定，与本次 `selected` 无关；
/// * `selected` 需要的段全部已存在 → 立即命中（不读 BLF）；
/// * 只缺一部分 → **立即返回**，缺失段由调用方转后台预取；
/// * 当前 key 目录完全不存在（首次构建）→ 单遍流水线并行解压过滤落盘并实时校验预算。
pub fn open_cache(
    options: &CacheOptions<'_>,
    messages: &[&MessagePlan],
    progress: &dyn Fn(Progress),
) -> Result<CacheOpen, CoreError> {
    open_cache_with_hooks(options, messages, progress, &|_| {}, &|| false, &[], &|_| {})
}

/// 与 [`open_cache`] 相同，额外支持字节进度回调 `on_bytes`、即时取消 `abort` 与边加载边出图 `on_preview`。
pub fn open_cache_with_hooks(
    options: &CacheOptions<'_>,
    messages: &[&MessagePlan],
    progress: &dyn Fn(Progress),
    on_bytes: &(dyn Fn(u64) + Sync),
    abort: &(dyn Fn() -> bool + Sync),
    preview_signals: &[StreamingSignalSpec],
    on_preview: &dyn Fn(PartialPreviewSnapshot),
) -> Result<CacheOpen, CoreError> {
    validate_budget(options.budget_mb)?;
    std::fs::create_dir_all(options.cache_dir).map_err(|err| {
        CoreError::new(
            DISK_FULL,
            format!(
                "无法创建帧缓存目录：{}（{err}）",
                options.cache_dir.display()
            ),
        )
    })?;

    let key = compute_cache_key(options.blf_paths, options.dbc_by_channel)?;
    let dir = options.cache_dir.join(&key);
    let required: BTreeSet<(u32, u32)> = messages
        .iter()
        .map(|message| (message.channel, message.frame_id))
        .collect();

    // meta 的 read-modify-write 与段文件写入全部在 key 锁内，避免同 key 的两个会话
    // 互相覆盖 meta（丢 messages）或截断对方正在写的段。锁外只做 key 计算（读 BLF 元信息）。
    let _lock = KeyLock::acquire(&dir, KEY_LOCK_TIMEOUT)?;

    if let Some((mut meta, pruned)) = load_existing_meta(&dir, &key) {
        let missing: Vec<(u32, u32)> = messages
            .iter()
            .filter(|message| meta.message_needs_cache(message))
            .map(|message| (message.channel, message.frame_id))
            .collect::<BTreeSet<_>>()
            .into_iter()
            .collect();
        if pruned {
            meta.cache_bytes = directory_bytes(&dir);
        }
        // 命中：需要的段全在；部分命中：已付过磁盘代价的段继续可用。两种都不读 BLF。
        if missing.is_empty() || !meta.messages.is_empty() {
            meta.last_used_at = now_millis();
            let (evicted, deleted) = enforce_lru(options.cache_dir, options.budget_mb, &key);
            if evicted > 0 {
                meta.warnings
                    .push(lru_warning(evicted, &deleted, options.budget_mb));
            }
            if pruned || evicted > 0 {
                meta.cache_bytes = directory_bytes(&dir);
            }
            // 一次写入同时落 `last_used_at` / 剔除结果 / LRU 说明，避免多次 RMW。
            write_meta(&dir, &meta)?;
            return Ok(CacheOpen {
                dir,
                meta,
                cache_hit: missing.is_empty(),
                evicted_bytes: evicted,
                missing,
            });
        }
        // meta 存在但没有任何有效段（例如上次建段中断）：按首次构建处理。
    }

    if abort() {
        return Err(CoreError::cancelled("已取消：用户在缓存构建阶段取消了任务"));
    }

    std::fs::create_dir_all(&dir).map_err(|err| {
        CoreError::new(
            DISK_FULL,
            format!("无法创建帧缓存目录：{}（{err}）", dir.display()),
        )
    })?;

    // 首次构建：单遍流水线并行解压过滤 + 实时预算检查 + 边落盘边输出渐进预览快照。
    let mut meta = build_segments_single_pass(
        &dir,
        options.blf_paths,
        messages,
        options.budget_mb,
        progress,
        on_bytes,
        false,
        None,
        abort,
        preview_signals,
        on_preview,
    )?;
    meta.created_at = now_millis();
    meta.last_used_at = meta.created_at;
    meta.key = key.clone();
    meta.dbc_hash = dbc_fingerprint(options.dbc_by_channel);
    meta.message_set = required.iter().copied().collect();
    meta.cache_bytes = 0;
    write_meta(&dir, &meta)?;

    let (evicted, deleted) = enforce_lru(options.cache_dir, options.budget_mb, &key);
    if evicted > 0 {
        meta.warnings
            .push(lru_warning(evicted, &deleted, options.budget_mb));
    }
    meta.cache_bytes = directory_bytes(&dir);
    write_meta(&dir, &meta)?;

    Ok(CacheOpen {
        dir,
        meta,
        cache_hit: false,
        evicted_bytes: evicted,
        missing: Vec::new(),
    })
}

/// 增量预取：只把 `messages` 中尚未缓存的报文写入同一个 key 目录。
///
/// 返回 `(更新后的 meta, 本次 LRU 删除的其它 key 字节数)`。
/// 调用方需保证 `key` 是当前会话的 key。
///
/// * 整个 read-modify-write **在 key 锁内**完成：锁内重新读盘 → 合并 → 原子写，
///   绝不回写调用方的内存旧快照，因此同 key 的两个会话不会丢 `messages`；
/// * `abort` 在每个进度检查点（约 50 ms）被调用一次，返回 true 即中止并返回
///   [`CACHE_ABORTED`]；中止时**不写** `meta.json`，已写的半成品段因未进 meta 而不可见。
pub fn prefetch_cache(
    options: &CacheOptions<'_>,
    key: &str,
    messages: &[&MessagePlan],
    progress: &dyn Fn(Progress),
    abort: &(dyn Fn() -> bool + Sync),
) -> Result<(CacheMeta, u64), CoreError> {
    prefetch_cache_with_bytes(options, key, messages, progress, &|_| {}, abort)
}

/// 与 [`prefetch_cache`] 相同，额外支持字节级进度回调 `on_bytes`。
pub fn prefetch_cache_with_bytes(
    options: &CacheOptions<'_>,
    key: &str,
    messages: &[&MessagePlan],
    progress: &dyn Fn(Progress),
    on_bytes: &(dyn Fn(u64) + Sync),
    abort: &(dyn Fn() -> bool + Sync),
) -> Result<(CacheMeta, u64), CoreError> {
    validate_budget(options.budget_mb)?;
    let dir = options.cache_dir.join(key);
    if abort() {
        return Err(prefetch_aborted());
    }
    let _lock = KeyLock::acquire(&dir, KEY_LOCK_TIMEOUT)?;
    let mut meta = read_meta(&dir)?;
    if meta.key != key || meta.format_version != CACHE_FORMAT_VERSION {
        return Err(CoreError::blf_parse(format!(
            "帧缓存元数据与 key 不匹配：{}",
            dir.display()
        )));
    }

    let missing: Vec<&MessagePlan> = messages
        .iter()
        .copied()
        .filter(|message| meta.message_needs_cache(message))
        .collect();
    if missing.is_empty() {
        let (evicted, deleted) = enforce_lru(options.cache_dir, options.budget_mb, key);
        if evicted > 0 {
            meta.warnings
                .push(lru_warning(evicted, &deleted, options.budget_mb));
            meta.cache_bytes = directory_bytes(&dir);
            write_meta(&dir, &meta)?;
        }
        return Ok((meta, evicted));
    }

    let additions = build_segments_single_pass(
        &dir,
        options.blf_paths,
        &missing,
        options.budget_mb,
        progress,
        on_bytes,
        true,
        Some(&meta),
        abort,
        &[],
        &|_| {},
    )?;
    meta.messages.extend(additions.messages);
    meta.messages
        .sort_by(|a, b| (a.channel, a.frame_id, &a.signal).cmp(&(b.channel, b.frame_id, &b.signal)));
    meta.message_set = meta
        .messages
        .iter()
        .map(|message| (message.channel, message.frame_id))
        .collect::<BTreeSet<_>>()
        .into_iter()
        .collect();
    meta.warnings.extend(additions.warnings);
    if additions.t_min.is_finite() && additions.t_max >= additions.t_min {
        meta.t_min = meta.t_min.min(additions.t_min);
        meta.t_max = meta.t_max.max(additions.t_max);
        if additions.abs_min_micros.is_some() {
            meta.abs_min_micros = match meta.abs_min_micros {
                Some(current) => additions.abs_min_micros.map(|value| current.min(value)),
                None => additions.abs_min_micros,
            };
        }
        if additions.abs_max_micros.is_some() {
            meta.abs_max_micros = match meta.abs_max_micros {
                Some(current) => additions.abs_max_micros.map(|value| current.max(value)),
                None => additions.abs_max_micros,
            };
        }
    }
    let (evicted, deleted) = enforce_lru(options.cache_dir, options.budget_mb, key);
    if evicted > 0 {
        meta.warnings
            .push(lru_warning(evicted, &deleted, options.budget_mb));
    }
    // 写回前再查一次 abort：`close()` 之后绝不再往磁盘写 meta。
    if abort() {
        return Err(prefetch_aborted());
    }
    meta.cache_bytes = directory_bytes(&dir);
    write_meta(&dir, &meta)?;
    Ok((meta, evicted))
}

fn prefetch_aborted() -> CoreError {
    CoreError::new(CACHE_ABORTED, "后台预取已因会话关闭而中止")
}

/// 读 `meta.json`。
pub fn read_meta(dir: &Path) -> Result<CacheMeta, CoreError> {
    let path = dir.join("meta.json");
    let text = std::fs::read(&path).map_err(|err| {
        CoreError::blf_parse(format!("读取帧缓存元数据失败：{}（{err}）", path.display()))
    })?;
    serde_json::from_slice(&text).map_err(|err| {
        CoreError::blf_parse(format!("解析帧缓存元数据失败：{}（{err}）", path.display()))
    })
}

// ---------------------------------------------------------------------------
// key 目录互斥（零依赖：`create_new(true)` 锁文件）与使用租约
// ---------------------------------------------------------------------------

/// `<key>/.lock` 的互斥守卫：`create_new(true)` 建锁文件，`Drop` 时删除。
///
/// 不引依赖、跨平台可用；抢不到就 5 ms 退避重试，最多等 `timeout`。
/// 锁文件年龄超过 [`KEY_LOCK_STALE`] 视为残留（进程被 kill 等），直接抢占，
/// 避免崩溃一次就永久卡住该 key。
struct KeyLock {
    path: PathBuf,
}

impl KeyLock {
    fn acquire(dir: &Path, timeout: Duration) -> Result<Self, CoreError> {
        std::fs::create_dir_all(dir).map_err(|err| {
            CoreError::new(
                DISK_FULL,
                format!("无法创建帧缓存目录：{}（{err}）", dir.display()),
            )
        })?;
        let path = dir.join(KEY_LOCK_FILE);
        let deadline = Instant::now() + timeout;
        loop {
            match OpenOptions::new().write(true).create_new(true).open(&path) {
                Ok(mut file) => {
                    // pid + 时间戳：只用于诊断与残留识别。
                    let _ = writeln!(file, "{} {}", std::process::id(), now_millis());
                    return Ok(Self { path });
                }
                Err(err) if err.kind() == ErrorKind::AlreadyExists => {
                    if lock_is_stale(&path) {
                        let _ = std::fs::remove_file(&path);
                        continue;
                    }
                    if Instant::now() >= deadline {
                        return Err(CoreError::new(
                            CACHE_LOCK_TIMEOUT,
                            format!(
                                "等待帧缓存锁超时：{}（另一个会话正在写同一 key）",
                                path.display()
                            ),
                        ));
                    }
                    std::thread::sleep(KEY_LOCK_RETRY);
                }
                Err(err) => {
                    return Err(CoreError::new(
                        DISK_FULL,
                        format!("创建帧缓存锁失败：{}（{err}）", path.display()),
                    ))
                }
            }
        }
    }
}

impl Drop for KeyLock {
    fn drop(&mut self) {
        let _ = std::fs::remove_file(&self.path);
    }
}

fn lock_is_stale(path: &Path) -> bool {
    let Ok(metadata) = std::fs::metadata(path) else {
        return false;
    };
    match metadata.modified() {
        Ok(modified) => modified
            .elapsed()
            .map(|age| age >= KEY_LOCK_STALE)
            .unwrap_or(false),
        Err(_) => false,
    }
}

/// 在 key 目录写一份“正在使用”租约 `.inuse-<pid>-<nonce>`，返回其路径。
///
/// `PlotSession::open` 时写入、`close` 时尽力删除；一次失败只是让 LRU 多等 10 分钟，无害。
pub fn acquire_lease(dir: &Path) -> Option<PathBuf> {
    static NONCE: AtomicU64 = AtomicU64::new(0);
    std::fs::create_dir_all(dir).ok()?;
    let nonce = NONCE.fetch_add(1, Ordering::Relaxed) ^ now_millis();
    let path = dir.join(format!(
        "{LEASE_PREFIX}{}-{nonce:x}",
        std::process::id()
    ));
    match OpenOptions::new().write(true).create_new(true).open(&path) {
        Ok(mut file) => {
            let _ = writeln!(file, "leased");
            Some(path)
        }
        Err(_) => None,
    }
}

/// 尽力删除租约文件（失败也无害）。
pub fn release_lease(path: &Path) {
    let _ = std::fs::remove_file(path);
}

/// 租约超时上限（30 分钟）：覆盖 `os._exit()` / 进程崩溃遗留的僵尸 `.inuse-*` 租约，
/// 避免缓存目录永久无法被 LRU 回收。
const LEASE_TTL_SECS: u64 = 30 * 60;

/// 目录里是否存在活跃租约（过期超过 TTL 的残留租约会被自动清理）。
pub fn has_lease(dir: &Path) -> bool {
    let Ok(entries) = std::fs::read_dir(dir) else {
        return false;
    };
    let now = SystemTime::now();
    let ttl = Duration::from_secs(LEASE_TTL_SECS);
    let mut active = false;
    for entry in entries.flatten() {
        let name = entry.file_name();
        if !name.to_string_lossy().starts_with(LEASE_PREFIX) {
            continue;
        }
        let stale = entry
            .metadata()
            .ok()
            .and_then(|m| m.modified().ok())
            .and_then(|t| now.duration_since(t).ok())
            .is_some_and(|age| age > ttl);
        if stale {
            let _ = std::fs::remove_file(entry.path());
        } else {
            active = true;
        }
    }
    active
}

/// 刷新 key 目录的 `last_used_at`（`view()` 节流调用）。
///
/// 锁内**重新读盘**再改这一个字段，绝不回写调用方的内存快照；抢不到锁就放弃
/// （best-effort，`timeout` 故意给得很短，避免拖慢 UI 的 `view()`）。
pub fn touch_meta(cache_dir: &Path, key: &str, timeout: Duration) -> Result<(), CoreError> {
    if key.is_empty() {
        return Ok(());
    }
    let dir = cache_dir.join(key);
    let _lock = KeyLock::acquire(&dir, timeout)?;
    let mut meta = read_meta(&dir)?;
    if meta.key != key || meta.format_version != CACHE_FORMAT_VERSION {
        return Err(CoreError::blf_parse(format!(
            "帧缓存元数据与 key 不匹配：{}",
            dir.display()
        )));
    }
    meta.last_used_at = now_millis();
    write_meta(&dir, &meta)
}

/// DBC 内容指纹（按通道号排序；读不到的文件把错误串也计入，保证 key 稳定）。
pub fn dbc_fingerprint(dbc_by_channel: &BTreeMap<u32, PathBuf>) -> String {
    let mut hasher = Sha256::new();
    for (channel, path) in dbc_by_channel {
        hasher.update(&channel.to_le_bytes());
        match std::fs::read(path) {
            Ok(bytes) => {
                hasher.update(&(bytes.len() as u64).to_le_bytes());
                hasher.update(&bytes);
            }
            Err(err) => {
                hasher.update(b"<missing>");
                hasher.update(err.to_string().as_bytes());
            }
        }
        hasher.update(&[0xff]);
    }
    hex(&hasher.finish())
}

/// 缓存 key：sha256(格式版本 ‖ 按路径排序的 [绝对路径, size, mtime] ‖ DBC 内容哈希)。
///
/// **不含 `selected` / 报文集合**：同一批数据源无论用户勾了哪些信号，key 都相同；
/// 报文段在同一个 key 目录内按需累积。
pub fn compute_cache_key(
    blf_paths: &[PathBuf],
    dbc_by_channel: &BTreeMap<u32, PathBuf>,
) -> Result<String, CoreError> {
    let mut sources: Vec<(PathBuf, SourceFileMeta)> = Vec::with_capacity(blf_paths.len());
    for path in blf_paths {
        let (abs, meta) = source_identity(path)?;
        sources.push((abs, meta));
    }
    sources.sort_by(|left, right| left.1.path.cmp(&right.1.path));

    let mut hasher = Sha256::new();
    hasher.update(CACHE_FORMAT_VERSION.as_bytes());
    hasher.update(&[0]);
    for (abs, meta) in &sources {
        hasher.update(meta.path.as_bytes());
        hasher.update(&[0]);
        hasher.update(&meta.size.to_le_bytes());
        hasher.update(&meta.mtime_secs.to_le_bytes());
        hasher.update(&meta.mtime_nanos.to_le_bytes());
        // 追加首尾 4KB 内容指纹（O(1) 耗时 <0.1ms），防范 FAT32/SMB 2 秒 mtime 精度下的旧缓存误命中。
        hash_file_head_tail(abs, meta.size, &mut hasher);
        hasher.update(&[0xff]);
    }
    hasher.update(b"DBC");
    hasher.update(dbc_fingerprint(dbc_by_channel).as_bytes());
    Ok(hex(&hasher.finish()))
}

/// 采样文件首 4KB 与尾 4KB 字节写入哈希器（纯 O(1) 定位读）。
fn hash_file_head_tail(path: &Path, size: u64, hasher: &mut Sha256) {
    let Ok(mut file) = File::open(path) else {
        return;
    };
    let mut buf = [0u8; 4096];
    if let Ok(n) = file.read(&mut buf) {
        hasher.update(&buf[..n]);
    }
    if size > 4096 {
        let tail_offset = size.saturating_sub(4096);
        if file.seek(SeekFrom::Start(tail_offset)).is_ok() {
            if let Ok(n) = file.read(&mut buf) {
                hasher.update(&buf[..n]);
            }
        }
    }
}

// ---------------------------------------------------------------------------
// 单遍流式并行建缓存（替代原两遍串行 scan_inputs + build_segments）
// ---------------------------------------------------------------------------

fn budget_error(need_bytes: u64, budget_mb: u64) -> CoreError {
    let need_mb = need_bytes.div_ceil(MIB);
    CoreError::new(
        CACHE_BUDGET_EXCEEDED,
        format!(
            "需要 {need_mb} MiB，上限 {budget_mb} MiB；可选：①提高上限(cache_budget_mb) ②减少所选报文 ③不建缓存继续但较慢"
        ),
    )
}

// ---------------------------------------------------------------------------
// 写盘
// ---------------------------------------------------------------------------

struct SegmentWriter {
    meta: CachedMessageMeta,
    path: PathBuf,
    /// 延迟到首帧命中时再打开写句柄；同时由 LRU 池限制打开句柄数 ≤ MAX_OPEN_WRITERS。
    writer: Option<BufWriter<File>>,
    created: bool,
    last_use_seq: u64,
    last_timestamp: f64,
    unsorted: bool,
    first_is_fd: Option<bool>,
    warned_mismatch: bool,
    /// `data.len() < dlc` 的帧数（按真实长度裁剪，**不得静默**）。
    short_payload_frames: u64,
}

impl SegmentWriter {
    fn open_handle(&mut self) -> Result<&mut BufWriter<File>, CoreError> {
        if self.writer.is_none() {
            let mut opts = OpenOptions::new();
            opts.create(true).write(true);
            if self.created {
                opts.append(true);
            } else {
                opts.truncate(true);
            }
            let handle = opts.open(&self.path).map_err(|err| {
                CoreError::new(
                    DISK_FULL,
                    format!("创建帧缓存文件失败：{}（{err}）", self.path.display()),
                )
            })?;
            self.created = true;
            self.writer = Some(BufWriter::with_capacity(512 * 1024, handle));
        }
        Ok(self.writer.as_mut().unwrap())
    }

    fn close_handle(&mut self) -> Result<(), CoreError> {
        if let Some(mut writer) = self.writer.take() {
            writer.flush().map_err(|err| {
                CoreError::new(
                    DISK_FULL,
                    format!("刷新帧缓存失败：{}（{err}）", self.path.display()),
                )
            })?;
        }
        Ok(())
    }

    /// 经典 CAN（17 字节）段运行中遇到 FD 帧时，原地升级为 73 字节段并补零保留已写记录。
    fn upgrade_classic_to_fd(&mut self) -> Result<(), CoreError> {
        self.close_handle()?;
        if self.created && self.meta.frames > 0 {
            let tmp_path = self.path.with_extension("bin.fd_upgrade.tmp");
            let src = File::open(&self.path).map_err(|err| {
                CoreError::blf_parse(format!("升级 FD 缓存段读取失败：{}（{err}）", self.path.display()))
            })?;
            let dst = OpenOptions::new()
                .create(true)
                .write(true)
                .truncate(true)
                .open(&tmp_path)
                .map_err(|err| {
                    CoreError::new(
                        DISK_FULL,
                        format!("升级 FD 缓存段创建临时文件失败：{}（{err}）", tmp_path.display()),
                    )
                })?;
            let mut reader = BufReader::with_capacity(128 * 1024, src);
            let mut writer = BufWriter::with_capacity(128 * 1024, dst);
            let mut src_rec = [0u8; CLASSIC_STRIDE];
            let mut dst_rec = [0u8; FD_STRIDE];
            for _ in 0..self.meta.frames {
                reader.read_exact(&mut src_rec).map_err(|err| {
                    let _ = std::fs::remove_file(&tmp_path);
                    CoreError::blf_parse(format!("升级 FD 缓存段读记录失败：{err}"))
                })?;
                dst_rec.fill(0);
                dst_rec[..CLASSIC_STRIDE].copy_from_slice(&src_rec);
                writer.write_all(&dst_rec).map_err(|err| {
                    let _ = std::fs::remove_file(&tmp_path);
                    CoreError::new(DISK_FULL, format!("升级 FD 缓存段写记录失败：{err}"))
                })?;
            }
            writer.flush().map_err(|err| {
                let _ = std::fs::remove_file(&tmp_path);
                CoreError::new(DISK_FULL, format!("升级 FD 缓存段刷新失败：{err}"))
            })?;
            drop(writer);
            drop(reader);
            std::fs::rename(&tmp_path, &self.path).map_err(|err| {
                let _ = std::fs::remove_file(&tmp_path);
                CoreError::new(DISK_FULL, format!("升级 FD 缓存段替换失败：{err}"))
            })?;
        }
        self.meta.stride = FD_STRIDE as u32;
        self.meta.is_fd = true;
        Ok(())
    }
}

fn ensure_writer_with_limit<'a>(
    writers: &'a mut [SegmentWriter],
    seg_idx: usize,
    open_count: &mut usize,
    use_seq: &mut u64,
) -> Result<&'a mut SegmentWriter, CoreError> {
    let already_open = writers[seg_idx].writer.is_some();
    if !already_open && *open_count >= MAX_OPEN_WRITERS {
        let victim = writers
            .iter()
            .enumerate()
            .filter(|(idx, s)| *idx != seg_idx && s.writer.is_some())
            .min_by_key(|(_, s)| s.last_use_seq)
            .map(|(idx, _)| idx);
        if let Some(v_idx) = victim {
            writers[v_idx].close_handle()?;
            *open_count = open_count.saturating_sub(1);
        }
    }
    *use_seq = use_seq.saturating_add(1);
    let seq = *use_seq;
    let seg = &mut writers[seg_idx];
    let was_none = seg.writer.is_none();
    seg.open_handle()?;
    if was_none {
        *open_count = open_count.saturating_add(1);
    }
    seg.last_use_seq = seq;
    Ok(seg)
}

fn cleanup_partial_segments(writers: &mut [SegmentWriter]) {
    for seg in writers.iter_mut() {
        let _ = seg.writer.take();
        if seg.created {
            let _ = std::fs::remove_file(&seg.path);
        }
    }
}

/// 严格 O(1) 内存的流式 min/max/mean 抽稀桶：点数到达 800 自动两两折叠为 400，峰值永不超 32 KiB/信号。
struct StreamBucket {
    t_sum: f64,
    min: f64,
    max: f64,
    sum: f64,
    count: u64,
}

struct StreamSignalAcc {
    spec: StreamingSignalSpec,
    buckets: Vec<StreamBucket>,
    min_dt: f64,
}

impl StreamSignalAcc {
    const MAX_BUCKETS: usize = 800;

    fn new(spec: StreamingSignalSpec) -> Self {
        Self {
            spec,
            buckets: Vec::with_capacity(Self::MAX_BUCKETS),
            min_dt: 0.0,
        }
    }

    #[allow(dead_code)]
    #[inline]
    fn push(&mut self, t: f64, val: f64) {
        if !val.is_finite() {
            return;
        }
        self.push_bucket(StreamBucket {
            t_sum: t,
            min: val,
            max: val,
            sum: val,
            count: 1,
        });
    }

    /// O(1) 合并由 Rayon 工作线程并行聚合好的单容器桶，避免主线程逐帧解码。
    #[inline]
    fn push_bucket(&mut self, incoming: StreamBucket) {
        if incoming.count == 0 {
            return;
        }
        let inc_t = incoming.t_sum / incoming.count as f64;
        if let Some(last) = self.buckets.last_mut() {
            let last_t = last.t_sum / last.count as f64;
            if self.min_dt > 0.0 && (inc_t - last_t).abs() <= self.min_dt {
                last.t_sum += incoming.t_sum;
                last.min = last.min.min(incoming.min);
                last.max = last.max.max(incoming.max);
                last.sum += incoming.sum;
                last.count += incoming.count;
                return;
            }
        }
        self.buckets.push(incoming);
        if self.buckets.len() >= Self::MAX_BUCKETS {
            self.fold_half();
        }
    }

    fn fold_half(&mut self) {
        let n = self.buckets.len();
        if n < 4 {
            return;
        }
        let mut out = Vec::with_capacity(Self::MAX_BUCKETS);
        let mut i = 0;
        while i + 1 < n {
            let a = &self.buckets[i];
            let b = &self.buckets[i + 1];
            out.push(StreamBucket {
                t_sum: a.t_sum + b.t_sum,
                min: a.min.min(b.min),
                max: a.max.max(b.max),
                sum: a.sum + b.sum,
                count: a.count + b.count,
            });
            i += 2;
        }
        if i < n {
            let a = &self.buckets[i];
            out.push(StreamBucket {
                t_sum: a.t_sum,
                min: a.min,
                max: a.max,
                sum: a.sum,
                count: a.count,
            });
        }
        if let (Some(first), Some(last)) = (out.first(), out.last()) {
            let t0 = first.t_sum / first.count as f64;
            let t1 = last.t_sum / last.count as f64;
            if t1 > t0 {
                self.min_dt = (t1 - t0) / (out.len().max(1) as f64);
            }
        }
        self.buckets = out;
    }

    fn snapshot(&self) -> Option<StreamingSeriesSnapshot> {
        if self.buckets.is_empty() {
            return None;
        }
        let mut t = Vec::with_capacity(self.buckets.len());
        let mut min = Vec::with_capacity(self.buckets.len());
        let mut max = Vec::with_capacity(self.buckets.len());
        let mut mean = Vec::with_capacity(self.buckets.len());
        for b in &self.buckets {
            let c = b.count as f64;
            t.push(b.t_sum / c);
            min.push(b.min);
            max.push(b.max);
            mean.push(b.sum / c);
        }
        Some(StreamingSeriesSnapshot {
            key: self.spec.key.clone(),
            channel: self.spec.channel,
            frame_id: self.spec.frame_id,
            message: self.spec.message.clone(),
            signal: self.spec.signal.name.clone(),
            enum_signal: (!self.spec.signal.enum_values.is_empty()).then(|| Arc::clone(&self.spec.signal)),
            unit: self.spec.unit.clone(),
            t,
            min,
            max,
            mean,
        })
    }
}

/// Rayon 工作线程按目标报文预打包好的连续落盘字节块（17B 经典 CAN 或 73B CAN FD）。
///
/// 相比逐帧传回 80B `FilteredRec`，内存流量缩小至 ~1/4.7，主线程只需每段一次 `write_all` 批量写盘。
struct SegPacked {
    seg_idx: u16,
    stride: u8,
    frames: u64,
    first_ts: f64,
    last_ts: f64,
    unsorted: bool,
    first_is_fd: bool,
    saw_mismatch: bool,
    short_payload_frames: u64,
    bytes: Vec<u8>,
}

impl SegPacked {
    fn upgrade_to_fd(&mut self) {
        if self.stride as usize == FD_STRIDE {
            return;
        }
        let n = self.frames as usize;
        let mut out = vec![0u8; n * FD_STRIDE];
        for i in 0..n {
            let src = &self.bytes[i * CLASSIC_STRIDE..(i + 1) * CLASSIC_STRIDE];
            out[i * FD_STRIDE..i * FD_STRIDE + CLASSIC_STRIDE].copy_from_slice(src);
        }
        self.bytes = out;
        self.stride = FD_STRIDE as u8;
    }

    #[inline]
    fn push_frame(&mut self, ts: f64, dlc: u8, data: &[u8], is_fd: bool) {
        let need_fd = is_fd || data.len() > PAYLOAD_CLASSIC;
        if self.frames == 0 {
            self.first_ts = ts;
            self.first_is_fd = is_fd;
        } else {
            if ts < self.last_ts {
                self.unsorted = true;
            }
            if is_fd != self.first_is_fd {
                self.saw_mismatch = true;
            }
        }
        if need_fd && self.stride as usize == CLASSIC_STRIDE {
            self.upgrade_to_fd();
        }
        let fd_seg = self.stride as usize == FD_STRIDE;
        if is_fd != fd_seg {
            self.saw_mismatch = true;
        }
        let payload_len = if fd_seg { PAYLOAD_FD } else { PAYLOAD_CLASSIC };
        let eff_len = (dlc as usize).min(data.len()).min(payload_len);
        let mut rec = [0u8; FD_STRIDE];
        rec[0..8].copy_from_slice(&ts.to_le_bytes());
        rec[8] = eff_len as u8;
        rec[9..9 + eff_len].copy_from_slice(&data[..eff_len]);
        let stride = self.stride as usize;
        self.bytes.extend_from_slice(&rec[..stride]);
        if data.len() < dlc as usize {
            self.short_payload_frames = self.short_payload_frames.saturating_add(1);
        }
        self.last_ts = ts;
        self.frames = self.frames.saturating_add(1);
    }
}

/// Rayon 工作线程本地轻量级抽稀桶（单容器最多保留 32 个桶）。
///
/// 避免把整个容器折叠成单个点（导致单容器小文件点数不足 2 无法触发流式预览），
/// 同时将大文件跨线程传回的数据量限制在 O(1) 常数级别。
struct LocalStreamAcc {
    buckets: Vec<StreamBucket>,
    min_dt: f64,
}

impl LocalStreamAcc {
    const MAX_BUCKETS: usize = 32;

    fn new() -> Self {
        Self {
            buckets: Vec::new(),
            min_dt: 0.0,
        }
    }

    #[inline]
    fn push(&mut self, t: f64, val: f64) {
        if let Some(last) = self.buckets.last_mut() {
            let last_t = last.t_sum / last.count as f64;
            if self.min_dt > 0.0 && (t - last_t).abs() <= self.min_dt {
                last.t_sum += t;
                last.min = last.min.min(val);
                last.max = last.max.max(val);
                last.sum += val;
                last.count += 1;
                return;
            }
        }
        self.buckets.push(StreamBucket {
            t_sum: t,
            min: val,
            max: val,
            sum: val,
            count: 1,
        });
        if self.buckets.len() >= Self::MAX_BUCKETS {
            self.fold_half();
        }
    }

    fn fold_half(&mut self) {
        let n = self.buckets.len();
        if n < 4 {
            return;
        }
        let mut out = Vec::with_capacity(Self::MAX_BUCKETS);
        let mut i = 0;
        while i + 1 < n {
            let a = &self.buckets[i];
            let b = &self.buckets[i + 1];
            out.push(StreamBucket {
                t_sum: a.t_sum + b.t_sum,
                min: a.min.min(b.min),
                max: a.max.max(b.max),
                sum: a.sum + b.sum,
                count: a.count + b.count,
            });
            i += 2;
        }
        if i < n {
            let a = &self.buckets[i];
            out.push(StreamBucket {
                t_sum: a.t_sum,
                min: a.min,
                max: a.max,
                sum: a.sum,
                count: a.count,
            });
        }
        if let (Some(first), Some(last)) = (out.first(), out.last()) {
            let t0 = first.t_sum / first.count as f64;
            let t1 = last.t_sum / last.count as f64;
            if t1 > t0 {
                self.min_dt = (t1 - t0) / (out.len().max(1) as f64);
            }
        }
        self.buckets = out;
    }
}

struct ChunkFiltered {
    frames_total: u64,
    raw_min: f64,
    raw_max: f64,
    segments: Vec<SegPacked>,
    preview_buckets: Vec<(usize, Vec<StreamBucket>)>,
}

fn build_segments_single_pass(
    dir: &Path,
    paths: &[PathBuf],
    messages: &[&MessagePlan],
    budget_mb: u64,
    progress: &dyn Fn(Progress),
    on_bytes: &(dyn Fn(u64) + Sync),
    append: bool,
    existing: Option<&CacheMeta>,
    abort: &(dyn Fn() -> bool + Sync),
    preview_signals: &[StreamingSignalSpec],
    on_preview: &dyn Fn(PartialPreviewSnapshot),
) -> Result<CacheMeta, CoreError> {
    let mut writers: Vec<SegmentWriter> = Vec::with_capacity(messages.len());
    let mut key_to_idx: fast_blf::FxHashMap<(u32, u32), u16> = fast_blf::FxHashMap::default();
    let mut mdf_sig_to_idx: std::collections::HashMap<(String, String), usize> =
        std::collections::HashMap::new();
    let mut warnings: Vec<String> = Vec::new();
    let mut files: Vec<SourceFileMeta> = Vec::with_capacity(paths.len());

    for message in messages {
        if message.channel == crate::mdf3::MDF_VIRTUAL_CHANNEL {
            for sig in &message.signals {
                let already = append
                    && existing
                        .map(|meta| meta.has_signal(message.channel, message.frame_id, &sig.name))
                        .unwrap_or(false);
                let map_key = (message.name.clone(), sig.name.clone());
                if already || mdf_sig_to_idx.contains_key(&map_key) {
                    continue;
                }
                let mut hasher = Sha256::new();
                hasher.update(sig.name.as_bytes());
                let sig_hash = hex(&hasher.finish());
                let short_hash = &sig_hash[..12];
                let file = format!(
                    "mdf_ch{}_id{}_{short_hash}.bin",
                    message.channel, message.frame_id
                );
                let path = dir.join(&file);
                let idx = writers.len();
                mdf_sig_to_idx.insert(map_key, idx);
                writers.push(SegmentWriter {
                    meta: CachedMessageMeta {
                        channel: message.channel,
                        frame_id: message.frame_id,
                        message: message.name.clone(),
                        file,
                        stride: SCALAR_F64_STRIDE as u32,
                        frames: 0,
                        is_fd: false,
                        signal: Some(sig.name.clone()),
                    },
                    path,
                    writer: None,
                    created: false,
                    last_use_seq: 0,
                    last_timestamp: f64::NEG_INFINITY,
                    unsorted: false,
                    first_is_fd: None,
                    warned_mismatch: false,
                    short_payload_frames: 0,
                });
            }
            continue;
        }
        let key = (message.channel, message.frame_id);
        let already = append
            && existing
                .map(|meta| meta.has_message(message.channel, message.frame_id))
                .unwrap_or(false);
        if already || key_to_idx.contains_key(&key) {
            continue;
        }
        let stride = if message.is_fd {
            FD_STRIDE
        } else {
            CLASSIC_STRIDE
        };
        let file = format!("ch{}_id{}.bin", message.channel, message.frame_id);
        let path = dir.join(&file);
        let idx = writers.len() as u16;
        key_to_idx.insert(key, idx);
        writers.push(SegmentWriter {
            meta: CachedMessageMeta {
                channel: message.channel,
                frame_id: message.frame_id,
                message: message.name.clone(),
                file,
                stride: stride as u32,
                frames: 0,
                is_fd: stride == FD_STRIDE,
                signal: None,
            },
            path,
            writer: None,
            created: false,
            last_use_seq: 0,
            last_timestamp: f64::NEG_INFINITY,
            unsorted: false,
            first_is_fd: None,
            warned_mismatch: false,
            short_payload_frames: 0,
        });
    }

    // 绑定渐进预览信号到对应 writer 下标，实现零查表实时解码抽稀。
    let mut stream_accs: Vec<StreamSignalAcc> = preview_signals
        .iter()
        .take(12)
        .cloned()
        .map(StreamSignalAcc::new)
        .collect();
    let mut seg_to_preview: Vec<Vec<usize>> = vec![Vec::new(); writers.len()];
    for (acc_idx, acc) in stream_accs.iter().enumerate() {
        if let Some(&seg_idx) = key_to_idx.get(&(acc.spec.channel, acc.spec.frame_id)) {
            seg_to_preview[seg_idx as usize].push(acc_idx);
        }
    }
    let has_streaming_preview = !stream_accs.is_empty();
    let preview_specs_ro: Vec<StreamingSignalSpec> =
        stream_accs.iter().map(|acc| acc.spec.clone()).collect();
    let initial_strides: Vec<u8> = writers.iter().map(|w| w.meta.stride as u8).collect();
    let preview_interval = Duration::from_millis(450);
    let mut last_preview_emit = Instant::now();

    let budget_limit = budget_mb.saturating_mul(MIB);
    let mut budget_used: u64 = 0;
    let mut open_count: usize = 0;
    let mut use_seq: u64 = 0;
    let mut raw_min = f64::INFINITY;
    let mut raw_max = f64::NEG_INFINITY;
    let mut abs_min_micros: Option<i64> = None;
    let mut abs_max_micros: Option<i64> = None;
    let mut frames_processed: u64 = 0;

    let cancel_err = || {
        if append {
            prefetch_aborted()
        } else {
            CoreError::cancelled("已取消：用户在缓存构建阶段取消了任务")
        }
    };

    let emit_preview_snapshot =
        |accs: &[StreamSignalAcc], rmin: f64, rmax: f64, abs_min: Option<i64>| {
            if !rmin.is_finite() || !rmax.is_finite() || rmax <= rmin {
                return;
            }
            let series: Vec<StreamingSeriesSnapshot> =
                accs.iter().filter_map(StreamSignalAcc::snapshot).collect();
            if series.iter().any(|s| s.t.len() >= 2) {
                on_preview(PartialPreviewSnapshot {
                    t_min: rmin,
                    t_max: rmax,
                    abs_min_micros: abs_min,
                    series,
                });
            }
        };

    // 按文件头录制启动时间升序处理输入文件，彻底消除多文件乱序拖入导致的
    // 「流式预览时间回跳」与不必要的全盘外部排序（sort_segment）开销。
    let mut ordered_inputs: Vec<(usize, &PathBuf, crate::decoder::FileTiming)> = paths
        .iter()
        .enumerate()
        .map(|(idx, p)| (idx, p, read_file_timing(p)))
        .collect();
    ordered_inputs.sort_by(|a, b| {
        let ta = a
            .2
            .wall
            .as_ref()
            .and_then(|w| w.epoch_seconds())
            .unwrap_or(a.2.header_epoch);
        let tb = b
            .2
            .wall
            .as_ref()
            .and_then(|w| w.epoch_seconds())
            .unwrap_or(b.2.header_epoch);
        let ka = if ta.is_finite() && ta > 0.0 { ta } else { f64::INFINITY };
        let kb = if tb.is_finite() && tb > 0.0 { tb } else { f64::INFINITY };
        ka.total_cmp(&kb).then_with(|| a.0.cmp(&b.0))
    });

    for (_orig_idx, path, timing) in ordered_inputs {
        if abort() {
            cleanup_partial_segments(&mut writers);
            return Err(cancel_err());
        }
        let (absolute, source) = source_identity(path)?;
        let file_size = source.size;
        files.push(source);
        let label = file_label(path);
        progress(Progress {
            phase: 1,
            stage: "cache".to_string(),
            done: 0,
            total: 1,
            file: Some(path.to_string_lossy().to_string()),
            frames_done: frames_processed,
            message: format!("正在构建缓存 {label}"),
        });

        let wall_micros = timing.wall.as_ref().and_then(|wall| wall.epoch_micros());

        let throttle = std::time::Duration::from_millis(50);
        let mut last_emit = std::time::Instant::now();
        let mut emitted_first = false;
        let reported_bytes = AtomicU64::new(0);
        let track_bytes = |delta: u64| {
            reported_bytes.fetch_add(delta, Ordering::Relaxed);
            on_bytes(delta);
        };

        if crate::mdf3::is_mdf3_path(path) {
            let mdf = match crate::mdf3::Mdf3File::open(path) {
                Ok(m) => m,
                Err(err) => {
                    warnings.push(format!("打开 DAT/MDF 文件失败（{label}）：{}", err.message));
                    continue;
                }
            };
            let cancel_atomic = std::sync::atomic::AtomicBool::new(false);
            let mut mdf_err: Option<CoreError> = None;
            for group in &mdf.groups {
                if abort() {
                    cancel_atomic.store(true, Ordering::Relaxed);
                    cleanup_partial_segments(&mut writers);
                    return Err(cancel_err());
                }
                let mut chan_indices: Vec<usize> = Vec::new();
                let mut writer_indices: Vec<usize> = Vec::new();
                for (ci, ch) in group.channels.iter().enumerate() {
                    if let Some(&widx) =
                        mdf_sig_to_idx.get(&(group.group_name.clone(), ch.name.clone()))
                    {
                        chan_indices.push(ci);
                        writer_indices.push(widx);
                    }
                }
                if chan_indices.is_empty() {
                    continue;
                }
                let res = mdf.stream_group_signals(
                    group,
                    &chan_indices,
                    &cancel_atomic,
                    &track_bytes,
                    |times, cols| {
                        if abort() {
                            cancel_atomic.store(true, Ordering::Relaxed);
                            return Err(cancel_err());
                        }
                        if let (Some(&first_t), Some(&last_t)) = (times.first(), times.last()) {
                            let bmin = times.iter().copied().fold(first_t, f64::min);
                            let bmax = times.iter().copied().fold(last_t, f64::max);
                            if bmin < raw_min {
                                raw_min = bmin;
                                abs_min_micros = if timing.wall.is_some() {
                                    absolute_micros(&timing, raw_min, wall_micros)
                                } else {
                                    None
                                };
                            }
                            if bmax > raw_max {
                                raw_max = bmax;
                                abs_max_micros = if timing.wall.is_some() {
                                    absolute_micros(&timing, raw_max, wall_micros)
                                } else {
                                    None
                                };
                            }
                        }
                        frames_processed += times.len() as u64;
                        for (local_i, &widx) in writer_indices.iter().enumerate() {
                            let col = &cols[local_i];
                            let mut rec_bytes = [0u8; SCALAR_F64_STRIDE];
                            for (ri, &t) in times.iter().enumerate() {
                                let Some(val) = col[ri] else {
                                    continue;
                                };
                                let projected =
                                    budget_used.saturating_add(SCALAR_F64_STRIDE as u64);
                                if projected > budget_limit {
                                    return Err(budget_error(projected, budget_mb));
                                }
                                let seg = ensure_writer_with_limit(
                                    &mut writers,
                                    widx,
                                    &mut open_count,
                                    &mut use_seq,
                                )?;
                                rec_bytes[0..8].copy_from_slice(&t.to_le_bytes());
                                rec_bytes[8..16].copy_from_slice(&val.to_le_bytes());
                                seg.writer.as_mut().unwrap().write_all(&rec_bytes).map_err(|err| {
                                    CoreError::new(DISK_FULL, format!("写入标量缓存失败：{err}"))
                                })?;
                                if t < seg.last_timestamp {
                                    seg.unsorted = true;
                                }
                                seg.last_timestamp = t;
                                seg.meta.frames += 1;
                                budget_used = projected;
                            }
                        }
                        if !emitted_first || last_emit.elapsed() >= throttle {
                            emitted_first = true;
                            last_emit = std::time::Instant::now();
                            progress(Progress {
                                phase: 1,
                                stage: "cache".to_string(),
                                done: 0,
                                total: 1,
                                file: Some(path.to_string_lossy().to_string()),
                                frames_done: frames_processed,
                                message: format!("正在构建缓存 {label}"),
                            });
                        }
                        Ok(())
                    },
                );
                if let Err(err) = res {
                    mdf_err = Some(err);
                    break;
                }
            }
            if let Some(err) = mdf_err {
                cleanup_partial_segments(&mut writers);
                return Err(err);
            }
            let reported = reported_bytes.load(Ordering::Relaxed);
            if file_size > reported {
                on_bytes(file_size - reported);
            }
            progress(Progress {
                phase: 1,
                stage: "cache".to_string(),
                done: 1,
                total: 1,
                file: Some(path.to_string_lossy().to_string()),
                frames_done: frames_processed,
                message: format!("缓存构建完成 {label}"),
            });
            continue;
        }

        // Rayon 工作线程：全核并行解压 + FxHashMap O(1) 过滤 + 按段预打包落盘字节 + 并行流式预览解码！
        let parse_chunk = |buf: &[u8],
                           start_ts: f64,
                           tail: &mut Vec<u8>|
         -> Result<(ChunkFiltered, Option<String>), CoreError> {
            let mut local_frames = 0u64;
            let mut local_min = f64::INFINITY;
            let mut local_max = f64::NEG_INFINITY;
            let mut segments: Vec<SegPacked> = Vec::new();
            let mut seg_slot: fast_blf::FxHashMap<u16, usize> = fast_blf::FxHashMap::default();
            let mut local_prev: Vec<LocalStreamAcc> = if has_streaming_preview {
                (0..preview_specs_ro.len())
                    .map(|_| LocalStreamAcc::new())
                    .collect()
            } else {
                Vec::new()
            };

            let perr = fast_blf::parse_buffer_frames::<CoreError>(buf, start_ts, tail, &mut |msg| {
                if msg.is_error_frame || msg.is_remote_frame || !msg.timestamp.is_finite() {
                    return Ok(());
                }
                let ts = msg.timestamp;
                if ts < local_min {
                    local_min = ts;
                }
                if ts > local_max {
                    local_max = ts;
                }
                local_frames += 1;

                let channel = msg.channel as u32 + 1;
                let frame_id = msg.arbitration_id | if msg.is_extended_id { 1 << 31 } else { 0 };
                if let Some(&seg_idx) = key_to_idx.get(&(channel, frame_id)) {
                    let slot = match seg_slot.get(&seg_idx) {
                        Some(&s) => s,
                        None => {
                            let s = segments.len();
                            let init_stride = initial_strides
                                .get(seg_idx as usize)
                                .copied()
                                .unwrap_or(CLASSIC_STRIDE as u8);
                            segments.push(SegPacked {
                                seg_idx,
                                stride: init_stride,
                                frames: 0,
                                first_ts: ts,
                                last_ts: f64::NEG_INFINITY,
                                unsorted: false,
                                first_is_fd: msg.is_fd,
                                saw_mismatch: false,
                                short_payload_frames: 0,
                                bytes: Vec::with_capacity(init_stride as usize * 32),
                            });
                            seg_slot.insert(seg_idx, s);
                            s
                        }
                    };
                    let sp = &mut segments[slot];
                    sp.push_frame(ts, msg.dlc, msg.data, msg.is_fd);

                    if has_streaming_preview {
                        let preview_list = &seg_to_preview[seg_idx as usize];
                        if !preview_list.is_empty() {
                            let max_pl = if sp.stride as usize == FD_STRIDE {
                                PAYLOAD_FD
                            } else {
                                PAYLOAD_CLASSIC
                            };
                            let eff_len = (msg.dlc as usize).min(msg.data.len()).min(max_pl);
                            let eff_data = &msg.data[..eff_len];
                            for &acc_idx in preview_list {
                                if let Ok(Some(val)) = decode_signal_bytes_opt(
                                    &preview_specs_ro[acc_idx].signal,
                                    eff_len as u8,
                                    eff_data,
                                ) {
                                    if val.is_finite() {
                                        local_prev[acc_idx].push(ts, val);
                                    }
                                }
                            }
                        }
                    }
                }
                Ok(())
            })?;
            let preview_buckets: Vec<(usize, Vec<StreamBucket>)> = local_prev
                .into_iter()
                .enumerate()
                .filter_map(|(i, acc)| {
                    if acc.buckets.is_empty() {
                        None
                    } else {
                        Some((i, acc.buckets))
                    }
                })
                .collect();
            Ok((
                ChunkFiltered {
                    frames_total: local_frames,
                    raw_min: local_min,
                    raw_max: local_max,
                    segments,
                    preview_buckets,
                },
                perr,
            ))
        };

        // 主线程批量聚合缓冲区：按 seg_idx 合并数百容器的段字节块，满 16 MiB 或文件结束时按 seg_idx 顺序一次刷盘，
        // 大幅减少 Windows NTFS 句柄切换与杀软扫描开销。
        let mut pending_segs: Vec<Option<SegPacked>> = (0..writers.len()).map(|_| None).collect();
        let mut pending_bytes: usize = 0;

        let flush_pending = |pending_segs: &mut [Option<SegPacked>],
                             pending_bytes: &mut usize,
                             writers: &mut [SegmentWriter],
                             budget_used: &mut u64,
                             open_count: &mut usize,
                             use_seq: &mut u64,
                             warnings: &mut Vec<String>|
         -> Result<(), CoreError> {
            if *pending_bytes == 0 {
                return Ok(());
            }
            for slot in pending_segs.iter_mut() {
                let Some(mut sp) = slot.take() else {
                    continue;
                };
                if sp.frames == 0 {
                    continue;
                }
                let seg_idx = sp.seg_idx as usize;

                // 检查是否需要从经典 CAN (17B) 升级到 FD (73B)
                let needs_upgrade = {
                    let seg = &mut writers[seg_idx];
                    if seg.first_is_fd.is_none() {
                        seg.first_is_fd = Some(sp.first_is_fd);
                    }
                    seg.meta.stride == CLASSIC_STRIDE as u32
                        && sp.stride as usize == FD_STRIDE
                };
                if needs_upgrade {
                    let extra_bytes = writers[seg_idx]
                        .meta
                        .frames
                        .saturating_mul((FD_STRIDE - CLASSIC_STRIDE) as u64);
                    let projected = budget_used.saturating_add(extra_bytes);
                    if projected > budget_limit {
                        return Err(budget_error(projected, budget_mb));
                    }
                    let seg = &mut writers[seg_idx];
                    let was_open = seg.writer.is_some();
                    seg.upgrade_classic_to_fd()?;
                    if was_open {
                        *open_count = open_count.saturating_sub(1);
                    }
                    *budget_used = projected;
                    if seg.first_is_fd == Some(false) && !seg.warned_mismatch {
                        seg.warned_mismatch = true;
                        warnings.push(format!(
                            "报文 Ch{}/{} 首帧为经典 CAN、后续出现 FD 帧；已按 FD 段（73 字节）截断写入",
                            seg.meta.channel, seg.meta.message
                        ));
                    }
                } else if writers[seg_idx].meta.stride == FD_STRIDE as u32
                    && sp.stride as usize == CLASSIC_STRIDE
                {
                    sp.upgrade_to_fd();
                }

                let write_len = sp.bytes.len() as u64;
                let next_used = budget_used.saturating_add(write_len);
                if next_used > budget_limit {
                    return Err(budget_error(next_used, budget_mb));
                }

                let seg = ensure_writer_with_limit(writers, seg_idx, open_count, use_seq)?;
                let fd_segment = seg.meta.stride == FD_STRIDE as u32;
                if (sp.saw_mismatch || sp.first_is_fd != fd_segment) && !seg.warned_mismatch {
                    seg.warned_mismatch = true;
                    warnings.push(format!(
                        "报文 Ch{}/{} 首帧与后续帧的 FD 标志不一致；按 {} 字节 stride 截断写入",
                        seg.meta.channel, seg.meta.message, seg.meta.stride
                    ));
                }
                if sp.unsorted || sp.first_ts < seg.last_timestamp {
                    seg.unsorted = true;
                }
                seg.last_timestamp = sp.last_ts;
                let writer = seg.writer.as_mut().unwrap();
                writer
                    .write_all(&sp.bytes)
                    .map_err(|err| CoreError::new(DISK_FULL, format!("写入帧缓存失败：{err}")))?;
                seg.short_payload_frames = seg
                    .short_payload_frames
                    .saturating_add(sp.short_payload_frames);
                seg.meta.frames = seg.meta.frames.saturating_add(sp.frames);
                *budget_used = next_used;
            }
            *pending_bytes = 0;
            Ok(())
        };

        let stream_res = fast_blf::stream_blf_parallel::<ChunkFiltered, CoreError>(
            path,
            true,
            &track_bytes,
            abort,
            &parse_chunk,
            |chunk| {
                frames_processed += chunk.frames_total;
                if chunk.raw_min < raw_min {
                    raw_min = chunk.raw_min;
                    abs_min_micros = if timing.wall.is_some() {
                        absolute_micros(&timing, raw_min, wall_micros)
                    } else {
                        None
                    };
                }
                if chunk.raw_max > raw_max {
                    raw_max = chunk.raw_max;
                    abs_max_micros = if timing.wall.is_some() {
                        absolute_micros(&timing, raw_max, wall_micros)
                    } else {
                        None
                    };
                }

                for mut sp in chunk.segments {
                    if sp.frames == 0 {
                        continue;
                    }
                    let seg_idx = sp.seg_idx as usize;
                    match &mut pending_segs[seg_idx] {
                        Some(dst) => {
                            let old_len = dst.bytes.len();
                            if dst.stride != sp.stride {
                                if dst.stride as usize == CLASSIC_STRIDE {
                                    dst.upgrade_to_fd();
                                } else {
                                    sp.upgrade_to_fd();
                                }
                            }
                            if sp.unsorted || sp.first_ts < dst.last_ts {
                                dst.unsorted = true;
                            }
                            if sp.saw_mismatch || sp.first_is_fd != dst.first_is_fd {
                                dst.saw_mismatch = true;
                            }
                            dst.last_ts = sp.last_ts;
                            dst.frames = dst.frames.saturating_add(sp.frames);
                            dst.short_payload_frames = dst
                                .short_payload_frames
                                .saturating_add(sp.short_payload_frames);
                            dst.bytes.extend_from_slice(&sp.bytes);
                            pending_bytes = pending_bytes
                                .saturating_add(dst.bytes.len().saturating_sub(old_len));
                        }
                        slot @ None => {
                            pending_bytes = pending_bytes.saturating_add(sp.bytes.len());
                            *slot = Some(sp);
                        }
                    }
                }

                // 实时预算快速拦截：即使尚未满 16 MiB 缓冲也绝不超预算落盘
                if budget_used.saturating_add(pending_bytes as u64) > budget_limit
                    || pending_bytes >= WRITE_COALESCE_BYTES
                {
                    flush_pending(
                        &mut pending_segs,
                        &mut pending_bytes,
                        &mut writers,
                        &mut budget_used,
                        &mut open_count,
                        &mut use_seq,
                        &mut warnings,
                    )?;
                }

                if has_streaming_preview {
                    for (acc_idx, buckets) in chunk.preview_buckets {
                        let acc = &mut stream_accs[acc_idx];
                        for bucket in buckets {
                            acc.push_bucket(bucket);
                        }
                    }
                }

                if abort() {
                    return Err(cancel_err());
                }
                if !emitted_first || last_emit.elapsed() >= throttle {
                    emitted_first = true;
                    last_emit = std::time::Instant::now();
                    progress(Progress {
                        phase: 1,
                        stage: "cache".to_string(),
                        done: 0,
                        total: 1,
                        file: Some(path.to_string_lossy().to_string()),
                        frames_done: frames_processed,
                        message: format!("正在构建缓存 {label}"),
                    });
                }
                if has_streaming_preview && last_preview_emit.elapsed() >= preview_interval {
                    last_preview_emit = Instant::now();
                    emit_preview_snapshot(&stream_accs, raw_min, raw_max, abs_min_micros);
                }
                Ok(())
            },
        );

        match stream_res {
            Ok(summary) => {
                if summary.aborted {
                    cleanup_partial_segments(&mut writers);
                    return Err(cancel_err());
                }
                if let Err(err) = flush_pending(
                    &mut pending_segs,
                    &mut pending_bytes,
                    &mut writers,
                    &mut budget_used,
                    &mut open_count,
                    &mut use_seq,
                    &mut warnings,
                ) {
                    cleanup_partial_segments(&mut writers);
                    return Err(err);
                }
                if let Some(err) = summary.parse_error {
                    warnings.push(format!(
                        "{} 解析告警（缓存已写入已读帧）：{err}",
                        absolute.display()
                    ));
                }
            }
            Err(Ok(open_err)) => {
                warnings.push(format!(
                    "{} 无法打开，已跳过缓存（{open_err}）",
                    absolute.display()
                ));
                let reported = reported_bytes.load(Ordering::Relaxed);
                if file_size > reported {
                    on_bytes(file_size - reported);
                }
                progress(Progress {
                    phase: 1,
                    stage: "cache".to_string(),
                    done: 1,
                    total: 1,
                    file: Some(path.to_string_lossy().to_string()),
                    frames_done: frames_processed,
                    message: format!("缓存写入失败 {label}"),
                });
                continue;
            }
            Err(Err(err)) => {
                cleanup_partial_segments(&mut writers);
                return Err(err);
            }
        }

        let reported = reported_bytes.load(Ordering::Relaxed);
        if file_size > reported {
            on_bytes(file_size - reported);
        }
        if has_streaming_preview {
            last_preview_emit = Instant::now();
            emit_preview_snapshot(&stream_accs, raw_min, raw_max, abs_min_micros);
        }
        progress(Progress {
            phase: 1,
            stage: "cache".to_string(),
            done: 1,
            total: 1,
            file: Some(path.to_string_lossy().to_string()),
            frames_done: frames_processed,
            message: format!("已缓存 {label}"),
        });
    }

    let mut unsorted_jobs: Vec<(PathBuf, usize, u64, String)> = Vec::new();
    let mut metas = Vec::with_capacity(writers.len());
    for mut segment in writers {
        if abort() {
            let _ = segment.close_handle();
            return Err(cancel_err());
        }
        if segment.writer.is_some() {
            segment.close_handle()?;
        } else if !segment.created {
            // 0 帧报文：补一个 0 字节文件以满足 `segment_is_valid` 校验（frames * stride == 0）。
            let _ = OpenOptions::new()
                .create(true)
                .write(true)
                .truncate(true)
                .open(&segment.path);
        }
        if segment.unsorted {
            unsorted_jobs.push((
                segment.path.clone(),
                segment.meta.stride as usize,
                segment.meta.frames,
                format!("Ch{}/{}", segment.meta.channel, segment.meta.message),
            ));
        }
        if segment.short_payload_frames > 0 {
            warnings.push(short_payload_warning(
                segment.meta.channel,
                &segment.meta.message,
                segment.short_payload_frames,
            ));
        }
        metas.push(segment.meta);
    }

    let unsorted_total = unsorted_jobs.len() as u64;
    if unsorted_total > 0 {
        progress(Progress {
            phase: 2,
            stage: "sort".to_string(),
            done: 0,
            total: unsorted_total,
            file: None,
            frames_done: frames_processed,
            message: format!("正在并行排序 {unsorted_total} 个乱序缓存段…"),
        });
        let sort_results: Vec<Result<(), CoreError>> = if unsorted_jobs.len() > 1 {
            unsorted_jobs
                .into_par_iter()
                .map(|(seg_path, stride, frames, _label)| {
                    if abort() {
                        return Err(cancel_err());
                    }
                    let _chunks = sort_segment(&seg_path, stride, frames)?;
                    Ok(())
                })
                .collect()
        } else {
            unsorted_jobs
                .into_iter()
                .map(|(seg_path, stride, frames, _label)| {
                    if abort() {
                        return Err(cancel_err());
                    }
                    let _chunks = sort_segment(&seg_path, stride, frames)?;
                    Ok(())
                })
                .collect()
        };
        for res in sort_results {
            res?;
        }
        progress(Progress {
            phase: 2,
            stage: "sort".to_string(),
            done: unsorted_total,
            total: unsorted_total,
            file: None,
            frames_done: frames_processed,
            message: format!("缓存段排序完成 ({unsorted_total}/{unsorted_total})"),
        });
    }
    metas.sort_by(|a, b| (a.channel, a.frame_id, &a.signal).cmp(&(b.channel, b.frame_id, &b.signal)));

    Ok(CacheMeta {
        format_version: CACHE_FORMAT_VERSION.to_string(),
        key: String::new(),
        dbc_hash: String::new(),
        message_set: Vec::new(),
        created_at: now_millis(),
        last_used_at: now_millis(),
        cache_bytes: 0,
        t_min: if raw_min.is_finite() { raw_min } else { 0.0 },
        t_max: if raw_max.is_finite() { raw_max } else { 0.0 },
        abs_min_micros,
        abs_max_micros,
        files,
        messages: metas,
        warnings,
    })
}

#[allow(dead_code)]
fn write_record(
    writer: &mut BufWriter<File>,
    timestamp: f64,
    dlc: u8,
    data: &[u8],
    fd: bool,
) -> Result<bool, CoreError> {
    let payload_len = if fd { PAYLOAD_FD } else { PAYLOAD_CLASSIC };
    let mut record = [0u8; FD_STRIDE];
    record[0..8].copy_from_slice(&timestamp.to_le_bytes());
    // P0 修复：记录的有效 DLC 不得超过实际 data 字节数，绝不把零填充暴露给解码层当真值。
    let effective_len = (dlc as usize).min(data.len()).min(payload_len);
    record[8] = effective_len as u8;
    if let Some(target) = record.get_mut(9..9 + effective_len) {
        target.copy_from_slice(&data[..effective_len]);
    }
    let stride = if fd { FD_STRIDE } else { CLASSIC_STRIDE };
    writer
        .write_all(&record[..stride])
        .map_err(|err| CoreError::new(DISK_FULL, format!("写入帧缓存失败：{err}")))?;
    Ok(data.len() < dlc as usize)
}

fn short_payload_warning(channel: u32, message: &str, frames: u64) -> String {
    format!(
        "报文 Ch{channel}/{message} 有 {frames} 帧 DLC 大于实际数据长度；已按真实字节长度裁剪，缺失高位信号已跳过"
    )
}

struct RawRecord {
    timestamp: f64,
    body: [u8; FD_STRIDE],
}

/// 时间戳比较：严格采用 IEEE 754 `total_cmp` 保证全序，杜绝 rustc driftsort 遇 NaN panic。
#[inline]
fn timestamp_cmp(a: f64, b: f64) -> std::cmp::Ordering {
    a.total_cmp(&b)
}

/// 单块能装多少条记录（按 `size_of::<RawRecord>()` 折算，至少 1 条）。
fn sort_chunk_capacity() -> usize {
    (SORT_CHUNK_BYTES / std::mem::size_of::<RawRecord>()).max(1)
}

/// 同目录临时文件登记表：`Drop` 时**无条件**清理（成功/失败/提前返回都清）。
struct TempFiles {
    base: PathBuf,
    next_id: u64,
    files: Vec<PathBuf>,
}

impl TempFiles {
    fn new(base: &Path) -> Self {
        Self {
            base: base.to_path_buf(),
            next_id: 0,
            files: Vec::new(),
        }
    }

    /// 生成并登记一个同目录临时文件（`<name>.<tag><id>.tmp`，便于随后 rename）。
    fn alloc(&mut self, tag: &str) -> PathBuf {
        let name = self
            .base
            .file_name()
            .map(|name| name.to_string_lossy().to_string())
            .unwrap_or_else(|| "segment".to_string());
        let path = self
            .base
            .with_file_name(format!("{name}.{tag}{}.tmp", self.next_id));
        self.next_id = self.next_id.saturating_add(1);
        self.files.push(path.clone());
        path
    }

    /// 登记一个指定的临时路径（例如最终写出的 `<name>.tmp`）。
    fn track(&mut self, path: PathBuf) -> PathBuf {
        self.files.push(path.clone());
        path
    }

    /// 从清理清单摘掉（即将 rename 成正式文件）。
    fn forget(&mut self, path: &Path) {
        self.files.retain(|candidate| candidate != path);
    }
}

impl Drop for TempFiles {
    fn drop(&mut self) {
        for path in &self.files {
            let _ = std::fs::remove_file(path);
        }
    }
}

/// 读一条记录（`stride` 字节）并解析时间戳。
fn read_raw_record(
    reader: &mut impl Read,
    stride: usize,
    path: &Path,
) -> Result<RawRecord, CoreError> {
    let mut body = [0u8; FD_STRIDE];
    let Some(buf) = body.get_mut(..stride) else {
        return Err(CoreError::blf_parse("帧缓存 stride 非法"));
    };
    reader.read_exact(buf).map_err(|err| {
        CoreError::blf_parse(format!("读取帧缓存失败：{}（{err}）", path.display()))
    })?;
    let mut ts = [0u8; 8];
    if let Some(head) = buf.get(..8) {
        ts.copy_from_slice(head);
    }
    Ok(RawRecord {
        timestamp: f64::from_le_bytes(ts),
        body,
    })
}

/// 把一批已排序记录写进临时文件（保持 17/73 字节既有布局）。
fn write_raw_records(path: &Path, records: &[RawRecord], stride: usize) -> Result<(), CoreError> {
    let handle = File::create(path).map_err(|err| {
        CoreError::new(
            DISK_FULL,
            format!("创建排序临时文件失败：{}（{err}）", path.display()),
        )
    })?;
    let mut writer = BufWriter::new(handle);
    for record in records {
        let Some(buf) = record.body.get(..stride) else {
            return Err(CoreError::blf_parse("帧缓存 stride 非法"));
        };
        writer.write_all(buf).map_err(|err| {
            CoreError::new(
                DISK_FULL,
                format!("写入排序临时文件失败：{}（{err}）", path.display()),
            )
        })?;
    }
    writer.flush().map_err(|err| {
        CoreError::new(
            DISK_FULL,
            format!("刷新排序临时文件失败：{}（{err}）", path.display()),
        )
    })?;
    Ok(())
}

/// 归并堆元素：按 `(timestamp, chunk, seq)` **升序**弹出（`BinaryHeap` 是最大堆，比较取反）。
///
/// `(chunk, seq)` 保证时间戳相等时也保持「块内原始顺序、块间原始顺序」——
/// 与单块稳定排序的结果逐字节一致。
struct MergeItem {
    timestamp: f64,
    chunk: usize,
    seq: u64,
    record: RawRecord,
}

impl PartialEq for MergeItem {
    fn eq(&self, other: &Self) -> bool {
        self.cmp(other) == std::cmp::Ordering::Equal
    }
}

impl Eq for MergeItem {}

impl PartialOrd for MergeItem {
    fn partial_cmp(&self, other: &Self) -> Option<std::cmp::Ordering> {
        Some(self.cmp(other))
    }
}

impl Ord for MergeItem {
    fn cmp(&self, other: &Self) -> std::cmp::Ordering {
        match timestamp_cmp(other.timestamp, self.timestamp) {
            std::cmp::Ordering::Equal => (other.chunk, other.seq).cmp(&(self.chunk, self.seq)),
            order => order,
        }
    }
}

/// k 路归并：并发打开 `chunks.len()` 个已排序临时块，按时间升序写进 `out`。
/// 返回写出的记录条数（调用方必须核对它等于 `frames`）。
fn merge_chunks<W: Write>(
    chunks: &[(PathBuf, u64)],
    out: &mut W,
    stride: usize,
) -> Result<u64, CoreError> {
    struct Cursor {
        reader: BufReader<File>,
        path: PathBuf,
        remaining: u64,
    }

    let mut cursors: Vec<Cursor> = Vec::with_capacity(chunks.len());
    for (path, count) in chunks {
        let file = File::open(path).map_err(|err| {
            CoreError::blf_parse(format!(
                "打开排序临时文件失败：{}（{err}）",
                path.display()
            ))
        })?;
        cursors.push(Cursor {
            reader: BufReader::new(file),
            path: path.clone(),
            remaining: *count,
        });
    }

    let mut heap: std::collections::BinaryHeap<MergeItem> =
        std::collections::BinaryHeap::with_capacity(cursors.len().saturating_add(1));
    for (index, cursor) in cursors.iter_mut().enumerate() {
        if cursor.remaining == 0 {
            continue;
        }
        let record = read_raw_record(&mut cursor.reader, stride, &cursor.path)?;
        cursor.remaining = cursor.remaining.saturating_sub(1);
        heap.push(MergeItem {
            timestamp: record.timestamp,
            chunk: index,
            seq: 0,
            record,
        });
    }

    let mut written: u64 = 0;
    while let Some(item) = heap.pop() {
        let Some(buf) = item.record.body.get(..stride) else {
            return Err(CoreError::blf_parse("帧缓存 stride 非法"));
        };
        out.write_all(buf)
            .map_err(|err| CoreError::new(DISK_FULL, format!("写入排序结果失败：{err}")))?;
        written = written.saturating_add(1);
        let Some(cursor) = cursors.get_mut(item.chunk) else {
            continue;
        };
        if cursor.remaining == 0 {
            continue;
        }
        let record = read_raw_record(&mut cursor.reader, stride, &cursor.path)?;
        cursor.remaining = cursor.remaining.saturating_sub(1);
        heap.push(MergeItem {
            timestamp: record.timestamp,
            chunk: item.chunk,
            seq: item.seq.saturating_add(1),
            record,
        });
    }
    Ok(written)
}

/// 分块外部排序一个时间戳回退的段文件，返回实际使用的**块数**（>1 即真的分了块）。
///
/// 契约：
/// * 内存上限 ≈ [`SORT_CHUNK_BYTES`]（每块 `RawRecord` ≈ 88 B），帧数上亿也不会 OOM；
/// * 临时文件（`<name>.sortN.tmp` / 多轮归并块 / 最终 `<name>.tmp`）全在同目录，
///   由 [`TempFiles`] 在 `Drop` 里清理 —— **成功、失败、提前返回都清**；
/// * 只在最后一步 `rename(<name>.tmp, <name>)`：任何异常路径下原段文件都保持
///   「排序前的完整内容」，绝不会出现写了一半或排了一半的段；
/// * 写出记录数必须等于 `frames`，否则报错（meta 的 `frames`/时间范围不会被写坏）。
pub fn sort_segment(path: &Path, stride: usize, frames: u64) -> Result<u64, CoreError> {
    if stride != SCALAR_F64_STRIDE && stride != CLASSIC_STRIDE && stride != FD_STRIDE {
        return Err(CoreError::blf_parse("帧缓存 stride 非法"));
    }
    if frames <= 1 {
        return Ok(0);
    }

    let mut temps = TempFiles::new(path);
    let capacity = sort_chunk_capacity();
    let mut reader = BufReader::new(File::open(path).map_err(|err| {
        CoreError::new(
            DISK_FULL,
            format!("重新打开帧缓存失败：{}（{err}）", path.display()),
        )
    })?);

    let mut chunks: Vec<(PathBuf, u64)> = Vec::new();
    let mut chunk_count: u64 = 0;
    let mut remaining = frames;
    while remaining > 0 {
        let want = remaining.min(capacity as u64);
        let mut records: Vec<RawRecord> = Vec::with_capacity(want.min(usize::MAX as u64) as usize);
        for _ in 0..want {
            records.push(read_raw_record(&mut reader, stride, path)?);
        }
        remaining -= want;
        records.sort_by(|a, b| timestamp_cmp(a.timestamp, b.timestamp));
        let chunk = temps.alloc("sort");
        write_raw_records(&chunk, &records, stride)?;
        drop(records);
        chunk_count = chunk_count.saturating_add(1);
        chunks.push((chunk, want));
    }
    drop(reader);

    // 扇入有界：块数超过上限时先多轮归并（每轮合并 SORT_MERGE_FANIN 块）。
    while chunks.len() > SORT_MERGE_FANIN {
        let mut next: Vec<(PathBuf, u64)> = Vec::new();
        for batch in chunks.chunks(SORT_MERGE_FANIN) {
            let merged = temps.alloc("merge");
            let written = {
                let mut writer = BufWriter::new(File::create(&merged).map_err(|err| {
                    CoreError::new(
                        DISK_FULL,
                        format!("创建排序临时文件失败：{}（{err}）", merged.display()),
                    )
                })?);
                let written = merge_chunks(batch, &mut writer, stride)?;
                writer.flush().map_err(|err| {
                    CoreError::new(
                        DISK_FULL,
                        format!("刷新排序临时文件失败：{}（{err}）", merged.display()),
                    )
                })?;
                written
            };
            next.push((merged, written));
        }
        chunks = next;
    }

    if chunks.len() == 1 {
        // 只有一块：排好序的临时块本身就是结果，直接改名，省一次全量拷贝。
        let Some((chunk, written)) = chunks.pop() else {
            return Err(CoreError::blf_parse("排序分块丢失"));
        };
        if written != frames {
            return Err(CoreError::blf_parse(format!(
                "排序记录数不一致：{written} != {frames}（{}）",
                path.display()
            )));
        }
        temps.forget(&chunk);
        return finish_sorted_segment(&chunk, path, &mut temps).map(|()| chunk_count);
    }

    let name = path
        .file_name()
        .map(|name| name.to_string_lossy().to_string())
        .unwrap_or_else(|| "segment".to_string());
    let output = temps.track(path.with_file_name(format!("{name}.tmp")));
    let written = {
        let mut writer = BufWriter::new(File::create(&output).map_err(|err| {
            CoreError::new(
                DISK_FULL,
                format!("创建排序结果失败：{}（{err}）", output.display()),
            )
        })?);
        let written = merge_chunks(&chunks, &mut writer, stride)?;
        writer.flush().map_err(|err| {
            CoreError::new(
                DISK_FULL,
                format!("刷新排序结果失败：{}（{err}）", output.display()),
            )
        })?;
        written
    };
    if written != frames {
        return Err(CoreError::blf_parse(format!(
            "排序记录数不一致：{written} != {frames}（{}）",
            path.display()
        )));
    }
    temps.forget(&output);
    finish_sorted_segment(&output, path, &mut temps).map(|()| chunk_count)
}

/// 把已排好序的 `source` 原子替换成段文件 `path`（失败时清理临时文件、保留原段）。
fn finish_sorted_segment(source: &Path, path: &Path, temps: &mut TempFiles) -> Result<(), CoreError> {
    if let Err(err) = std::fs::rename(source, path) {
        let _ = std::fs::remove_file(source);
        temps.forget(source);
        return Err(CoreError::new(
            DISK_FULL,
            format!("替换帧缓存失败：{}（{err}）", path.display()),
        ));
    }
    Ok(())
}

// ---------------------------------------------------------------------------
// 命中、预算与 LRU
// ---------------------------------------------------------------------------

/// 读取当前 key 的 meta；与 key/格式版本不匹配时视为没有缓存。
///
/// 会剔除磁盘上已丢失或长度与 `frames * stride` 不一致的段描述（部分损坏不拖垮整份缓存）。
/// 返回 `(meta, 是否有段被剔除)`。
fn load_existing_meta(dir: &Path, key: &str) -> Option<(CacheMeta, bool)> {
    let mut meta = read_meta(dir).ok()?;
    if meta.key != key || meta.format_version != CACHE_FORMAT_VERSION {
        return None;
    }
    let before = meta.messages.len();
    meta.messages
        .retain(|message| segment_is_valid(dir, message));
    let pruned = meta.messages.len() != before;
    if pruned {
        meta.messages
            .sort_by_key(|message| (message.channel, message.frame_id));
        meta.message_set = meta
            .messages
            .iter()
            .map(|message| (message.channel, message.frame_id))
            .collect();
    }
    Some((meta, pruned))
}

fn segment_is_valid(dir: &Path, message: &CachedMessageMeta) -> bool {
    let s = message.stride as usize;
    if s != SCALAR_F64_STRIDE && s != CLASSIC_STRIDE && s != FD_STRIDE {
        return false;
    }
    let Ok(metadata) = std::fs::metadata(message.path(dir)) else {
        return false;
    };
    metadata.is_file() && metadata.len() == message.frames.saturating_mul(message.stride as u64)
}

fn lru_warning(evicted: u64, deleted: &[String], budget_mb: u64) -> String {
    if deleted.is_empty() {
        format!("缓存目录超过 {budget_mb} MiB 上限，LRU 已删除 {evicted} 字节的其它 key")
    } else {
        format!(
            "缓存目录超过 {budget_mb} MiB 上限，LRU 已删除 {} 字节的其它 key（{}）",
            evicted,
            deleted.join("、")
        )
    }
}

/// 目录上限：总字节超预算时按 `created_at` 从旧到新删**其它** key，绝不删当前 key。
/// 返回 `(删除的字节数, 被删除的 key 列表)`。
fn enforce_lru(cache_dir: &Path, budget_mb: u64, current_key: &str) -> (u64, Vec<String>) {
    let budget = budget_mb.saturating_mul(MIB);
    let now = now_millis();
    let Ok(entries) = std::fs::read_dir(cache_dir) else {
        return (0, Vec::new());
    };
    let mut total: u64 = 0;
    let mut removable: Vec<(u64, PathBuf, u64, String)> = Vec::new();
    for entry in entries.flatten() {
        let path = entry.path();
        if !path.is_dir() {
            continue;
        }
        let bytes = directory_bytes(&path);
        total = total.saturating_add(bytes);
        let name = entry.file_name().to_string_lossy().to_string();
        if name == current_key {
            continue;
        }
        // 有活跃租约的 key 一律不动（会话正开着它；过期僵尸租约已被 has_lease 清理）。
        if has_lease(&path) {
            continue;
        }
        if let Ok(meta) = read_meta(&path) {
            // 最近 10 分钟被 open/view 用过的 key 也不动，避免删掉用户正在看的缓存。
            if now.saturating_sub(meta.last_used_at) < RECENT_USE_WINDOW_MILLIS {
                continue;
            }
            // 真 LRU：按最近使用时间排序（不再是按 created_at 的 FIFO）。
            removable.push((meta.last_used_at.max(meta.created_at), path, bytes, name));
        } else {
            // 损坏或缺少 meta.json 的僵尸目录（无活跃锁/租约）：优先纳入清理队列，避免永久占配额。
            let mtime_ms = entry
                .metadata()
                .ok()
                .and_then(|m| m.modified().ok())
                .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
                .map(|d| d.as_millis() as u64)
                .unwrap_or(0);
            if now.saturating_sub(mtime_ms) >= RECENT_USE_WINDOW_MILLIS {
                removable.push((0, path, bytes, name));
            }
        }
    }
    if total <= budget {
        return (0, Vec::new());
    }
    removable.sort_by_key(|(last_used_at, _, _, _)| *last_used_at);
    let mut evicted = 0u64;
    let mut deleted = Vec::new();
    for (_, path, bytes, name) in removable {
        if total <= budget {
            break;
        }
        // 只删 cache_dir 的直接子目录，且绝不删当前正在用的 key；删除前避免踩到正在建缓存的锁。
        let direct_child = path.parent() == Some(cache_dir);
        let different_key = path.file_name().and_then(|name| name.to_str()) != Some(current_key);
        let locked =
            path.join(KEY_LOCK_FILE).exists() && !lock_is_stale(&path.join(KEY_LOCK_FILE));
        if direct_child && different_key && !locked && std::fs::remove_dir_all(&path).is_ok() {
            total = total.saturating_sub(bytes);
            evicted = evicted.saturating_add(bytes);
            deleted.push(name);
        }
    }
    (evicted, deleted)
}

fn directory_bytes(dir: &Path) -> u64 {
    let Ok(entries) = std::fs::read_dir(dir) else {
        return 0;
    };
    let mut total = 0u64;
    for entry in entries.flatten() {
        let path = entry.path();
        if let Ok(meta) = entry.metadata() {
            if meta.is_file() {
                total = total.saturating_add(meta.len());
            }
        }
        if path.is_dir() {
            total = total.saturating_add(directory_bytes(&path));
        }
    }
    total
}

fn write_meta(dir: &Path, meta: &CacheMeta) -> Result<(), CoreError> {
    let bytes = serde_json::to_vec_pretty(meta)
        .map_err(|err| CoreError::blf_parse(format!("序列化帧缓存元数据失败：{err}")))?;
    let tmp = dir.join(format!("meta.{}.tmp", std::process::id()));
    std::fs::write(&tmp, &bytes).map_err(|err| {
        CoreError::new(
            DISK_FULL,
            format!("写入帧缓存元数据失败：{}（{err}）", tmp.display()),
        )
    })?;
    let target = dir.join("meta.json");
    // Rust std::fs::rename 在 Windows 上已使用 MOVEFILE_REPLACE_EXISTING，无需先 remove_file。
    std::fs::rename(&tmp, &target).map_err(|err| {
        let _ = std::fs::remove_file(&tmp);
        CoreError::new(
            DISK_FULL,
            format!("替换帧缓存元数据失败：{}（{err}）", target.display()),
        )
    })
}

fn source_identity(path: &Path) -> Result<(PathBuf, SourceFileMeta), CoreError> {
    let metadata = std::fs::metadata(path).map_err(|err| {
        CoreError::new(
            BLF_OPEN,
            format!("无法读取 BLF 文件信息：{}（{err}）", path.display()),
        )
    })?;
    let absolute = std::fs::canonicalize(path).unwrap_or_else(|_| path.to_path_buf());
    let modified = metadata.modified().ok();
    let (mtime_secs, mtime_nanos) = modified
        .and_then(|time| time.duration_since(UNIX_EPOCH).ok())
        .map(|duration| (duration.as_secs(), duration.subsec_nanos()))
        .unwrap_or((0, 0));
    Ok((
        absolute.clone(),
        SourceFileMeta {
            path: absolute.to_string_lossy().to_string(),
            size: metadata.len(),
            mtime_secs,
            mtime_nanos,
        },
    ))
}

fn absolute_micros(
    timing: &crate::decoder::FileTiming,
    raw: f64,
    wall_micros: Option<i64>,
) -> Option<i64> {
    let wall_micros = wall_micros?;
    let delta = (raw - timing.header_epoch) * 1_000_000.0;
    if !delta.is_finite() {
        return None;
    }
    Some((wall_micros as f64 + delta).round() as i64)
}

fn now_millis() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|duration| duration.as_millis().min(u64::MAX as u128) as u64)
        .unwrap_or(0)
}

fn file_label(path: &Path) -> String {
    path.file_name()
        .and_then(|name| name.to_str())
        .map(str::to_string)
        .unwrap_or_else(|| path.to_string_lossy().to_string())
}

// ---------------------------------------------------------------------------
// 随机读取
// ---------------------------------------------------------------------------

/// 从 `offset` 读满 `buf`；Unix 用 `FileExt::read_at`，Windows 用 `FileExt::seek_read`。
#[cfg(unix)]
pub fn read_at_exact(file: &File, buf: &mut [u8], offset: u64) -> std::io::Result<()> {
    use std::os::unix::fs::FileExt;
    file.read_exact_at(buf, offset)
}

/// Windows 的 `seek_read` 可能短读，这里循环直到读满或 EOF。
#[cfg(windows)]
pub fn read_at_exact(file: &File, buf: &mut [u8], offset: u64) -> std::io::Result<()> {
    use std::os::windows::fs::FileExt;
    let mut done = 0usize;
    while done < buf.len() {
        let read = file.seek_read(&mut buf[done..], offset + done as u64)?;
        if read == 0 {
            return Err(std::io::Error::new(
                std::io::ErrorKind::UnexpectedEof,
                "seek_read reached EOF",
            ));
        }
        done += read;
    }
    Ok(())
}

/// 其它平台的兜底（任务只要求 Unix/Windows；保留可编译性）。
#[cfg(not(any(unix, windows)))]
pub fn read_at_exact(file: &File, buf: &mut [u8], offset: u64) -> std::io::Result<()> {
    use std::io::{Seek, SeekFrom};
    let mut handle = file.try_clone()?;
    handle.seek(SeekFrom::Start(offset))?;
    handle.read_exact(buf)
}

/// 读取缓存段中的一条记录。
pub fn read_record_at(
    dir: &Path,
    message: &CachedMessageMeta,
    index: u64,
) -> Result<CachedRecord, CoreError> {
    let path = message.path(dir);
    let file = File::open(&path).map_err(|err| {
        CoreError::new(
            BLF_OPEN,
            format!("打开帧缓存失败：{}（{err}）", path.display()),
        )
    })?;
    read_record_at_file(&file, message, index, &path)
}

/// 与 [`read_record_at`] 相同，但复用已打开的句柄（`view` 边界帧兜底专用）。
pub fn read_record_at_file(
    file: &File,
    message: &CachedMessageMeta,
    index: u64,
    path: &Path,
) -> Result<CachedRecord, CoreError> {
    if index >= message.frames {
        return Err(CoreError::blf_parse(format!(
            "帧缓存索引越界：{} >= {}",
            index, message.frames
        )));
    }
    let stride = message.stride as usize;
    let mut buf = [0u8; FD_STRIDE];
    let Some(target) = buf.get_mut(..stride) else {
        return Err(CoreError::blf_parse("帧缓存 stride 非法"));
    };
    read_at_exact(file, target, index.saturating_mul(stride as u64)).map_err(|err| {
        CoreError::blf_parse(format!("读取帧缓存失败：{}（{err}）", path.display()))
    })?;
    let mut timestamp = [0u8; 8];
    if let Some(head) = buf.get(..8) {
        timestamp.copy_from_slice(head);
    }
    let mut payload = [0u8; PAYLOAD_FD];
    let (dlc, data_len) = if stride == SCALAR_F64_STRIDE {
        payload[..8].copy_from_slice(&buf[8..16]);
        (8u8, 8usize)
    } else {
        let dlc = buf.get(8).copied().unwrap_or(0);
        let data_len = if stride == FD_STRIDE {
            PAYLOAD_FD
        } else {
            PAYLOAD_CLASSIC
        };
        if let Some(source) = buf.get(9..9 + data_len) {
            if let Some(target) = payload.get_mut(..data_len) {
                target.copy_from_slice(source);
            }
        }
        (dlc, data_len)
    };
    Ok(CachedRecord {
        timestamp: f64::from_le_bytes(timestamp),
        dlc,
        payload,
        data_len,
    })
}

/// 从已读取的缓存记录解码物理值：标量段（stride=16）直接取 `f64`，CAN 段走 DBC 位域解码。
#[inline]
pub fn decode_cached_record(
    message: &CachedMessageMeta,
    signal: &SignalPlan,
    record: &CachedRecord,
) -> Option<f64> {
    if message.stride as usize == SCALAR_F64_STRIDE {
        let val = f64::from_le_bytes(record.payload[0..8].try_into().ok()?);
        val.is_finite().then_some(val)
    } else {
        let data_len = record.data_len.min(record.payload.len());
        decode_signal_bytes_opt(signal, record.dlc, &record.payload[..data_len])
            .ok()
            .flatten()
            .filter(|v| v.is_finite())
    }
}

/// 批量一次 `read_at` 读取连续 `count` 条原始记录（用于 `view` 边界帧兜底，大幅减少 `pread`）。
pub fn read_records_range_file(
    file: &File,
    message: &CachedMessageMeta,
    start: u64,
    count: usize,
    path: &Path,
) -> Result<Vec<CachedRecord>, CoreError> {
    if count == 0 {
        return Ok(Vec::new());
    }
    if start.saturating_add(count as u64) > message.frames {
        return Err(CoreError::blf_parse(format!(
            "帧缓存区间越界：{}..{} > {}",
            start,
            start.saturating_add(count as u64),
            message.frames
        )));
    }
    let stride = message.stride as usize;
    let byte_len = count.saturating_mul(stride);
    let mut buf = vec![0u8; byte_len];
    read_at_exact(file, &mut buf, start.saturating_mul(stride as u64)).map_err(|err| {
        CoreError::blf_parse(format!("批量读取帧缓存失败：{}（{err}）", path.display()))
    })?;
    let mut out = Vec::with_capacity(count);
    for idx in 0..count {
        let off = idx * stride;
        let rec = &buf[off..off + stride];
        let ts_bytes: [u8; 8] = rec[0..8].try_into().unwrap();
        let mut payload = [0u8; PAYLOAD_FD];
        let (dlc, data_len) = if stride == SCALAR_F64_STRIDE {
            payload[..8].copy_from_slice(&rec[8..16]);
            (8u8, 8usize)
        } else {
            let dlc = rec[8];
            let data_len = if stride == FD_STRIDE {
                PAYLOAD_FD
            } else {
                PAYLOAD_CLASSIC
            };
            payload[..data_len].copy_from_slice(&rec[9..9 + data_len]);
            (dlc, data_len)
        };
        out.push(CachedRecord {
            timestamp: f64::from_le_bytes(ts_bytes),
            dlc,
            payload,
            data_len,
        });
    }
    Ok(out)
}

/// 读取缓存段第 `index` 条记录的时间戳（二分专用，只读 8 字节）。
pub fn read_timestamp_at(file: &File, stride: usize, index: u64) -> Result<f64, CoreError> {
    let mut buf = [0u8; 8];
    read_at_exact(file, &mut buf, index.saturating_mul(stride as u64))
        .map_err(|err| CoreError::blf_parse(format!("读取帧缓存时间戳失败：{err}")))?;
    Ok(f64::from_le_bytes(buf))
}

/// 批量一次 `read_at` 读取从 `start` 开始连续 `count` 条记录的时间戳（消除小窗口数万次 `pread`）。
pub fn read_timestamps_range(
    file: &File,
    stride: usize,
    start: u64,
    count: usize,
) -> Result<Vec<f64>, CoreError> {
    if count == 0 || stride < 8 {
        return Ok(Vec::new());
    }
    let byte_len = count.saturating_mul(stride);
    let mut buf = vec![0u8; byte_len];
    read_at_exact(file, &mut buf, start.saturating_mul(stride as u64))
        .map_err(|err| CoreError::blf_parse(format!("批量读取帧缓存时间戳失败：{err}")))?;
    let mut out = Vec::with_capacity(count);
    for idx in 0..count {
        let off = idx * stride;
        let bytes: [u8; 8] = buf[off..off + 8].try_into().unwrap();
        out.push(f64::from_le_bytes(bytes));
    }
    Ok(out)
}

/// 在已排序的缓存段上二分定位 `[t0, t1]` 的记录下标范围（闭区间）。
pub fn find_record_range(
    file: &File,
    stride: usize,
    frames: u64,
    mut t0: f64,
    mut t1: f64,
) -> Result<Option<(u64, u64)>, CoreError> {
    if frames == 0 {
        return Ok(None);
    }
    if t0 > t1 {
        std::mem::swap(&mut t0, &mut t1);
    }
    // lower_bound: 第一个 >= t0。
    let mut lo = 0u64;
    let mut hi = frames;
    while lo < hi {
        let mid = lo + (hi - lo) / 2;
        let ts = read_timestamp_at(file, stride, mid)?;
        if ts < t0 {
            lo = mid + 1;
        } else {
            hi = mid;
        }
    }
    let start = lo;
    if start >= frames {
        return Ok(None);
    }
    // upper_bound: 第一个 > t1，再减一。
    let mut lo = start;
    let mut hi = frames;
    while lo < hi {
        let mid = lo + (hi - lo) / 2;
        let ts = read_timestamp_at(file, stride, mid)?;
        if ts <= t1 {
            lo = mid + 1;
        } else {
            hi = mid;
        }
    }
    let end = lo.saturating_sub(1);
    if end < start {
        Ok(None)
    } else {
        Ok(Some((start, end)))
    }
}

// ---------------------------------------------------------------------------
// SHA-256（不新增依赖；只用于缓存 key）
// ---------------------------------------------------------------------------

struct Sha256 {
    state: [u32; 8],
    buffer: [u8; 64],
    buffered: usize,
    length: u64,
}

impl Sha256 {
    fn new() -> Self {
        Self {
            state: [
                0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab,
                0x5be0cd19,
            ],
            buffer: [0u8; 64],
            buffered: 0,
            length: 0,
        }
    }

    fn update(&mut self, mut data: &[u8]) {
        self.length = self.length.wrapping_add(data.len() as u64);
        if self.buffered > 0 {
            let need = 64 - self.buffered;
            let take = need.min(data.len());
            if let (Some(target), Some(source)) = (
                self.buffer.get_mut(self.buffered..self.buffered + take),
                data.get(..take),
            ) {
                target.copy_from_slice(source);
            }
            self.buffered += take;
            data = data.get(take..).unwrap_or(&[]);
            if self.buffered == 64 {
                let block = self.buffer;
                self.compress(&block);
                self.buffered = 0;
            }
        }
        while data.len() >= 64 {
            let mut block = [0u8; 64];
            block.copy_from_slice(&data[..64]);
            self.compress(&block);
            data = &data[64..];
        }
        if !data.is_empty() {
            if let Some(target) = self.buffer.get_mut(..data.len()) {
                target.copy_from_slice(data);
            }
            self.buffered = data.len();
        }
    }

    fn finish(mut self) -> [u8; 32] {
        let bit_len = self.length.wrapping_mul(8);
        self.update(&[0x80]);
        while self.buffered != 56 {
            self.update(&[0]);
        }
        self.update(&bit_len.to_be_bytes());
        let mut out = [0u8; 32];
        for (index, word) in self.state.iter().enumerate() {
            let bytes = word.to_be_bytes();
            if let Some(target) = out.get_mut(index * 4..index * 4 + 4) {
                target.copy_from_slice(&bytes);
            }
        }
        out
    }

    fn compress(&mut self, block: &[u8; 64]) {
        const K: [u32; 64] = [
            0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4,
            0xab1c5ed5, 0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe,
            0x9bdc06a7, 0xc19bf174, 0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f,
            0x4a7484aa, 0x5cb0a9dc, 0x76f988da, 0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7,
            0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967, 0x27b70a85, 0x2e1b2138, 0x4d2c6dfc,
            0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85, 0xa2bfe8a1, 0xa81a664b,
            0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070, 0x19a4c116,
            0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
            0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7,
            0xc67178f2,
        ];
        let mut w = [0u32; 64];
        for i in 0..16 {
            let base = i * 4;
            if let Some(bytes) = block.get(base..base + 4) {
                w[i] = u32::from_be_bytes([bytes[0], bytes[1], bytes[2], bytes[3]]);
            }
        }
        for i in 16..64 {
            let s0 = w[i - 15].rotate_right(7) ^ w[i - 15].rotate_right(18) ^ (w[i - 15] >> 3);
            let s1 = w[i - 2].rotate_right(17) ^ w[i - 2].rotate_right(19) ^ (w[i - 2] >> 10);
            w[i] = w[i - 16]
                .wrapping_add(s0)
                .wrapping_add(w[i - 7])
                .wrapping_add(s1);
        }
        let mut a = self.state[0];
        let mut b = self.state[1];
        let mut c = self.state[2];
        let mut d = self.state[3];
        let mut e = self.state[4];
        let mut f = self.state[5];
        let mut g = self.state[6];
        let mut h = self.state[7];
        for i in 0..64 {
            let s1 = e.rotate_right(6) ^ e.rotate_right(11) ^ e.rotate_right(25);
            let ch = (e & f) ^ ((!e) & g);
            let temp1 = h
                .wrapping_add(s1)
                .wrapping_add(ch)
                .wrapping_add(K[i])
                .wrapping_add(w[i]);
            let s0 = a.rotate_right(2) ^ a.rotate_right(13) ^ a.rotate_right(22);
            let maj = (a & b) ^ (a & c) ^ (b & c);
            let temp2 = s0.wrapping_add(maj);
            h = g;
            g = f;
            f = e;
            e = d.wrapping_add(temp1);
            d = c;
            c = b;
            b = a;
            a = temp1.wrapping_add(temp2);
        }
        self.state[0] = self.state[0].wrapping_add(a);
        self.state[1] = self.state[1].wrapping_add(b);
        self.state[2] = self.state[2].wrapping_add(c);
        self.state[3] = self.state[3].wrapping_add(d);
        self.state[4] = self.state[4].wrapping_add(e);
        self.state[5] = self.state[5].wrapping_add(f);
        self.state[6] = self.state[6].wrapping_add(g);
        self.state[7] = self.state[7].wrapping_add(h);
    }
}

fn hex(bytes: &[u8]) -> String {
    const DIGITS: &[u8; 16] = b"0123456789abcdef";
    let mut out = String::with_capacity(bytes.len() * 2);
    for byte in bytes {
        out.push(DIGITS[(byte >> 4) as usize] as char);
        out.push(DIGITS[(byte & 0x0f) as usize] as char);
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sha256_known_vector() {
        let mut hasher = Sha256::new();
        hasher.update(b"abc");
        assert_eq!(
            hex(&hasher.finish()),
            "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
        );
    }

    #[test]
    fn budget_bounds_are_32_to_8192() {
        assert!(validate_budget(32).is_ok());
        assert!(validate_budget(8192).is_ok());
        assert!(validate_budget(31).is_err());
        assert!(validate_budget(8193).is_err());
    }

    #[test]
    fn budget_error_lists_three_actions() {
        let err = budget_error(300 * MIB, 32);
        assert_eq!(err.code, CACHE_BUDGET_EXCEEDED);
        assert!(err.message.contains("需要 300 MiB"), "{}", err.message);
        assert!(err.message.contains("上限 32 MiB"), "{}", err.message);
        assert!(err.message.contains("①提高上限(cache_budget_mb)"));
        assert!(err.message.contains("②减少所选报文"));
        assert!(err.message.contains("③不建缓存继续但较慢"));
    }

    fn fake_meta(key: &str, created_at: u64) -> CacheMeta {
        CacheMeta {
            format_version: CACHE_FORMAT_VERSION.to_string(),
            key: key.to_string(),
            dbc_hash: String::new(),
            message_set: Vec::new(),
            created_at,
            // 历史 key 等价于“很久没用过”，可被回收。
            last_used_at: 0,
            cache_bytes: 0,
            t_min: 0.0,
            t_max: 1.0,
            abs_min_micros: None,
            abs_max_micros: None,
            files: Vec::new(),
            messages: Vec::new(),
            warnings: Vec::new(),
        }
    }

    fn fake_message(name: &str, frame_id: u32) -> CachedMessageMeta {
        CachedMessageMeta {
            channel: 1,
            frame_id,
            message: name.to_string(),
            file: format!("ch1_id{frame_id}.bin"),
            stride: CLASSIC_STRIDE as u32,
            frames: 0,
            is_fd: false,
            signal: None,
        }
    }

    #[test]
    fn lru_deletes_oldest_but_never_current_key() {
        let dir = tempfile::tempdir().expect("临时目录");
        for (name, created_at) in [("old", 1u64), ("middle", 2), ("current", 3)] {
            let key_dir = dir.path().join(name);
            std::fs::create_dir_all(&key_dir).expect("创建 key 目录");
            std::fs::write(key_dir.join("ch1_id1.bin"), [0u8; 8]).expect("写入数据");
            write_meta(&key_dir, &fake_meta(name, created_at)).expect("写 meta");
        }
        let (evicted, deleted) = enforce_lru(dir.path(), 0, "current");
        assert!(evicted > 0, "必须回报删除字节数");
        assert_eq!(deleted.len(), 2, "应删除两个旧 key：{deleted:?}");
        assert!(!dir.path().join("old").exists(), "最旧的 key 应被删");
        assert!(!dir.path().join("middle").exists(), "次旧的 key 应被删");
        assert!(
            dir.path().join("current").exists(),
            "当前正在用的 key 绝不能删"
        );
    }

    /// A2：两个线程各自“读 meta → 加自己那部分 → 写回”，结束时两边都必须还在。
    ///
    /// 旧实现（无锁 RMW）下，后写的一方会把对方刚写进去的 `messages` 覆盖掉。
    #[test]
    fn concurrent_meta_merge_keeps_both_message_sets() {
        let dir = tempfile::tempdir().expect("临时目录");
        let key = "racekey";
        let key_dir = dir.path().join(key);
        std::fs::create_dir_all(&key_dir).expect("创建 key 目录");
        write_meta(&key_dir, &fake_meta(key, 1)).expect("写初始 meta");

        let handles: Vec<_> = [("A", 0x100u32), ("B", 0x200u32)]
            .into_iter()
            .map(|(name, frame_id)| {
                let key_dir = key_dir.clone();
                std::thread::spawn(move || {
                    for _ in 0..25 {
                        let _lock = KeyLock::acquire(&key_dir, KEY_LOCK_TIMEOUT).expect("拿锁");
                        // 锁内重新读盘 → 合并 → 原子写：绝不回写内存旧快照。
                        let mut meta = read_meta(&key_dir).expect("锁内读 meta");
                        if !meta.messages.iter().any(|message| message.message == name) {
                            meta.messages.push(fake_message(name, frame_id));
                        }
                        meta.message_set = meta
                            .messages
                            .iter()
                            .map(|message| (message.channel, message.frame_id))
                            .collect();
                        write_meta(&key_dir, &meta).expect("锁内写 meta");
                    }
                })
            })
            .collect();
        for handle in handles {
            handle.join().expect("等待线程");
        }

        let meta = read_meta(&key_dir).expect("读最终 meta");
        assert!(
            meta.messages.iter().any(|message| message.message == "A"),
            "并发的 A 必须还在：{:?}",
            meta.messages
        );
        assert!(
            meta.messages.iter().any(|message| message.message == "B"),
            "并发的 B 必须还在：{:?}",
            meta.messages
        );
    }

    /// A3：持有租约的 key 即使预算为 0 也不能删；无租约的旧 key 必须被删。
    #[test]
    fn lru_skips_leased_key_and_keeps_it_alive() {
        let dir = tempfile::tempdir().expect("临时目录");
        let leased_dir = dir.path().join("leased");
        let stale_dir = dir.path().join("stale");
        for (path, key, created_at) in [
            (&leased_dir, "leased", 1u64),
            (&stale_dir, "stale", 2),
        ] {
            std::fs::create_dir_all(path).expect("创建 key 目录");
            std::fs::write(path.join("ch1_id1.bin"), [0u8; 16]).expect("写入数据");
            write_meta(path, &fake_meta(key, created_at)).expect("写 meta");
        }
        let lease = acquire_lease(&leased_dir).expect("写租约");
        assert!(has_lease(&leased_dir));

        // 预算 0 ⇒ 目录一定超预算，但带租约的 key 必须被跳过。
        let (evicted, deleted) = enforce_lru(dir.path(), 0, "someone-else");
        assert!(evicted > 0, "无租约的旧 key 必须被删并回报字节数");
        assert_eq!(deleted, vec!["stale".to_string()], "只该删 stale：{deleted:?}");
        assert!(leased_dir.exists(), "持有租约的 key 绝不能删");
        assert!(!stale_dir.exists(), "无租约的旧 key 必须被删");

        // 租约释放后（模拟 close）它才回到可回收候选。
        release_lease(&lease);
        assert!(!has_lease(&leased_dir));
        let (evicted, deleted) = enforce_lru(dir.path(), 0, "someone-else");
        assert!(evicted > 0 && deleted == vec!["leased".to_string()]);
        assert!(!leased_dir.exists());
    }

    /// A3 补充：`last_used_at` 在近 10 分钟内的 key 也不参与 LRU。
    #[test]
    fn lru_skips_recently_used_key() {
        let dir = tempfile::tempdir().expect("临时目录");
        let recent_dir = dir.path().join("recent");
        std::fs::create_dir_all(&recent_dir).expect("创建 key 目录");
        std::fs::write(recent_dir.join("ch1_id1.bin"), [0u8; 16]).expect("写入数据");
        let mut meta = fake_meta("recent", 1);
        meta.last_used_at = now_millis();
        write_meta(&recent_dir, &meta).expect("写 meta");

        let (evicted, deleted) = enforce_lru(dir.path(), 0, "someone-else");
        assert_eq!(evicted, 0, "刚用过的不该删：{deleted:?}");
        assert!(recent_dir.exists());
    }

    /// A4：写入记录的 DLC 必须被夹到段容量，且源 data 短于 DLC 时必须回报（→ warnings）。
    #[test]
    fn write_record_clamps_dlc_and_reports_short_payload() {
        let dir = tempfile::tempdir().expect("临时目录");
        let classic = dir.path().join("classic.bin");
        {
            let mut writer = BufWriter::new(File::create(&classic).expect("建文件"));
            // dlc=64 落在 17 字节经典段上 ⇒ 只能写 8；且 data 只有 8 字节 ⇒ 短 payload。
            let short = write_record(&mut writer, 1.0, 64, &[0xAAu8; 8], false).expect("写记录");
            assert!(short, "dlc=64 > data.len()=8 必须回报短 payload");
            let short = write_record(&mut writer, 2.0, 8, &[0u8; 4], false).expect("写记录");
            assert!(short, "dlc=8 > data.len()=4 必须回报短 payload");
            writer.flush().expect("刷新");
        }
        let bytes = std::fs::read(&classic).expect("读回记录");
        assert_eq!(bytes.len(), CLASSIC_STRIDE * 2);
        assert_eq!(bytes[8], 8, "dlc=64 必须被夹到经典段容量 8");
        assert_eq!(bytes[9], 0xAA, "真实 payload 必须保留");
        assert_eq!(
            bytes[CLASSIC_STRIDE + 8],
            4,
            "data 仅 4 字节时落盘有效长度必须为 4（禁止用 0 伪造字节 4..8）"
        );

        // CAN FD 段：容量 64，短帧落盘真实长度 8，完整 64 字节帧落盘 64。
        let fd = dir.path().join("fd.bin");
        {
            let mut writer = BufWriter::new(File::create(&fd).expect("建文件"));
            let short = write_record(&mut writer, 3.0, 64, &[0x55u8; 8], true).expect("写记录");
            assert!(short, "FD 段 dlc=64 > data.len()=8 必须回报");
            let short = write_record(&mut writer, 4.0, 64, &[0x55u8; 64], true).expect("写记录");
            assert!(!short, "data 满足 dlc 时不得报警");
            writer.flush().expect("刷新");
        }
        let bytes = std::fs::read(&fd).expect("读回 FD 记录");
        assert_eq!(bytes.len(), FD_STRIDE * 2);
        assert_eq!(bytes[8], 8, "FD 短帧有效长度不得超过真实 data.len()=8");
        assert_eq!(bytes[FD_STRIDE + 8], 64, "FD 满帧容量 64，dlc=64 不被夹");

        let warning = short_payload_warning(1, "MsgA", 7);
        assert!(warning.contains("Ch1/MsgA"), "{warning}");
        assert!(warning.contains('7'), "告警必须带计数：{warning}");
    }

    /// A2 配套：`touch_meta` 只改 `last_used_at`，不丢其它字段（锁内重新读盘）。
    #[test]
    fn touch_meta_only_refreshes_last_used_at() {
        let dir = tempfile::tempdir().expect("临时目录");
        let key = "touchkey";
        let key_dir = dir.path().join(key);
        std::fs::create_dir_all(&key_dir).expect("创建 key 目录");
        let mut meta = fake_meta(key, 5);
        meta.messages.push(fake_message("MsgA", 0x100));
        write_meta(&key_dir, &meta).expect("写 meta");

        touch_meta(dir.path(), key, KEY_LOCK_TIMEOUT).expect("刷新 last_used_at");
        let after = read_meta(&key_dir).expect("读 meta");
        assert!(after.last_used_at > 0);
        assert_eq!(after.created_at, 5, "不得改动其它字段");
        assert_eq!(after.messages.len(), 1, "不得丢 messages");
    }
}
