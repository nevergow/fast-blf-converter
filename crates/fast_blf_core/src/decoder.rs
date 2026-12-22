//! BLF 扫描与 DBC 解码计划（Step 2a + 深度加固版）。
//!
//! 本模块负责：
//! 1. 把若干通道的 DBC 预编译成 `DecodePlan`（`(channel_1based, frame_id) -> MessagePlan` 的
//!    O(1) 查表，支持进程级 DBC 缓存、多路复用信号 `M`/`mN`、IEEE 754 `SIG_VALTYPE_` 浮点、
//!    `VAL_` 枚举值表与保留名/重复名预消歧）；
//! 2. `scan_file` / `scan_file_cancellable` 只读 BLF 帧头，跳过错误帧/远程帧与非有限时间戳，
//!    按抽样上限统计中位数周期（防亿帧 OOM），完整汇总 `is_fd`；
//! 3. `process_file` / `process_file_cancellable` 零分配热路径解码并按独立 `run_<pid>_<nonce>`
//!    子目录落盘 LZ4Raw Parquet 分片，同步记录每分片 `t_min / t_max` 与总缓冲内存预算。
//!
//! 两条不可动摇的铁律（见 `docs/DEPS.md` §1）：
//! * **通道号**：`blf_asc` 给 0-based（Ch1 → 0），本模块在入口处**只转换一次**
//!   `let ch = msg.channel as u32 + 1;`，之后全用 1-based。
//! * **帧 ID 归一化**：`id | if is_extended { 1<<31 }`，与 `can_dbc::MessageId::raw()` 对齐，
//!   标准帧 `0x123` 绝不能命中扩展帧 key。

use std::collections::{BTreeMap, HashMap, HashSet};
use std::fs::File;
use std::io::Read;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Mutex, OnceLock};
use std::time::{Duration, Instant, UNIX_EPOCH};

use blf_asc::BlfReader;
use can_dbc::{
    ByteOrder as DbcByteOrder, Dbc, MultiplexIndicator, NumericValue, Signal as DbcSignal,
    SignalExtendedValueType, ValueType as DbcValueType,
};
use chrono::{DateTime, NaiveDate, Utc};
use polars::prelude::*;

use crate::bit_slice::{decode_physical_typed, extract_bits, ByteOrder, SignalValueType};
use crate::dbc_norm::normalize_dbc_bytes;
use crate::error::CoreError;
use crate::fast_blf;

pub(crate) mod cancel;
mod enum_values;
pub(crate) mod progress;
use self::progress::{DecodeProgress, Dispatch};

/// 绝对时间口径要求 BLF 文件头携带可用墙钟，但文件头无效（Step 7b）。
pub const BAD_TIME_HEADER: &str = "BAD_TIME_HEADER";

/// `scan_file` 每个 `(channel, frame_id)` 保留的间隔样本上限（防大文件 OOM）。
const MAX_CYCLE_SAMPLES: usize = 2048;

/// 热路径检查时钟与取消标志的帧步长（2 的幂，位与零开销）。
#[allow(dead_code)]
const HOT_LOOP_POLL_MASK: u64 = 0x0FFF;

/// 进程级 DBC 解析缓存条目上限。
const MAX_DBC_CACHE_ENTRIES: usize = 64;

/// 进度回调载荷（字段与 `docs/INTERFACE.md` §2 一一对应）。
#[derive(Debug, Clone, PartialEq)]
pub struct Progress {
    pub phase: u8,
    pub stage: String,
    pub done: u64,
    pub total: u64,
    pub file: Option<String>,
    pub frames_done: u64,
    pub message: String,
}

/// 统一格式化 BLF 解析错误，对已知不支持的压缩容器（如 LZMA）追加中文人话指引。
pub fn format_blf_parse_error(raw: impl std::fmt::Display) -> String {
    let text = raw.to_string();
    let lower = text.to_ascii_lowercase();
    if lower.contains("compression")
        || lower.contains("lzma")
        || lower.contains("unsupported")
        || lower.contains("method")
    {
        format!(
            "解析 BLF 时出错：{text}（提示：该文件可能使用了当前版本不支持的压缩容器，如 LZMA；请先在 CANoe/CANalyzer 中另存为标准 zlib 压缩或未压缩 BLF 后重试）"
        )
    } else {
        format!("解析 BLF 时出错：{text}")
    }
}

/// BLF 文件头里的录制机墙钟时间（`SYSTEMTIME`，**不含时区**）。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct WallClock {
    pub year: u16,
    pub month: u16,
    pub day: u16,
    pub hour: u16,
    pub minute: u16,
    pub second: u16,
    pub millis: u16,
}

impl WallClock {
    /// 字段范围校验：magic 之外的无效判定全部收敛在这里（含 `millis <= 999`）。
    pub fn is_valid(&self) -> bool {
        self.year >= 1601
            && (1..=12).contains(&self.month)
            && (1..=31).contains(&self.day)
            && self.hour <= 23
            && self.minute <= 59
            && self.second <= 59
            && self.millis <= 999
    }

    pub fn epoch_seconds(&self) -> Option<f64> {
        let naive = self.naive_datetime()?;
        let dt: DateTime<Utc> = DateTime::from_naive_utc_and_offset(naive, Utc);
        Some(dt.timestamp() as f64 + self.millis as f64 / 1000.0)
    }

    pub fn epoch_micros(&self) -> Option<i64> {
        let naive = self.naive_datetime()?;
        let dt: DateTime<Utc> = DateTime::from_naive_utc_and_offset(naive, Utc);
        Some(dt.timestamp() * 1_000_000 + self.millis as i64 * 1000)
    }

    fn naive_datetime(&self) -> Option<chrono::NaiveDateTime> {
        let date = NaiveDate::from_ymd_opt(self.year as i32, self.month as u32, self.day as u32)?;
        date.and_hms_opt(self.hour as u32, self.minute as u32, self.second as u32)
    }
}

/// 单个输入文件的头部时间基准。
#[derive(Debug, Clone)]
pub struct FileTiming {
    pub path: PathBuf,
    pub wall: Option<WallClock>,
    pub header_epoch: f64,
}

/// 读输入文件头的墙钟时间（BLF 走 `SYSTEMTIME`，INCA `.dat`/MDF 3.x 走 `HDBLOCK` 启动时间）。
pub fn read_file_timing(path: &Path) -> FileTiming {
    if crate::mdf3::is_mdf3_path(path) {
        return crate::mdf3::read_mdf3_timing(path);
    }
    let mut wall = None;
    let mut header_epoch = 0.0;

    if let Some(bytes) = read_header_bytes(path) {
        if bytes.len() >= 56 && &bytes[0..4] == b"LOGG" {
            let mut arr = [0u16; 8];
            for i in 0..8 {
                arr[i] = u16::from_le_bytes([bytes[40 + i * 2], bytes[40 + i * 2 + 1]]);
            }
            let candidate = WallClock {
                year: arr[0],
                month: arr[1],
                day: arr[3],
                hour: arr[4],
                minute: arr[5],
                second: arr[6],
                millis: arr[7],
            };
            if candidate.is_valid() {
                if let Some(epoch) = candidate.epoch_seconds() {
                    wall = Some(candidate);
                    header_epoch = epoch;
                }
            }
        }
    }

    if wall.is_none() {
        if let Ok(mut reader) = BlfReader::open(path) {
            for msg in reader.by_ref() {
                if !msg.is_error_frame && !msg.is_remote_frame && msg.timestamp.is_finite() {
                    header_epoch = msg.timestamp;
                    break;
                }
            }
        }
    }

    FileTiming {
        path: path.to_path_buf(),
        wall,
        header_epoch,
    }
}

fn read_header_bytes(path: &Path) -> Option<Vec<u8>> {
    let mut file = File::open(path).ok()?;
    let mut buf = vec![0u8; 144];
    let mut total = 0usize;
    while total < buf.len() {
        match file.read(&mut buf[total..]) {
            Ok(0) => break,
            Ok(n) => total += n,
            Err(_) => return None,
        }
    }
    buf.truncate(total);
    Some(buf)
}

/// 全局限：本次任务**全部输入文件全部帧**的最小 `msg.timestamp`。
#[derive(Debug)]
pub struct GlobalMin {
    bits: AtomicU64,
}

impl GlobalMin {
    pub fn new() -> Self {
        Self {
            bits: AtomicU64::new(f64::INFINITY.to_bits()),
        }
    }

    pub fn observe(&self, timestamp: f64) {
        if !timestamp.is_finite() {
            return;
        }
        let mut current = self.bits.load(Ordering::Relaxed);
        loop {
            let current_value = f64::from_bits(current);
            if timestamp >= current_value {
                return;
            }
            match self.bits.compare_exchange_weak(
                current,
                timestamp.to_bits(),
                Ordering::AcqRel,
                Ordering::Relaxed,
            ) {
                Ok(_) => return,
                Err(actual) => current = actual,
            }
        }
    }

    pub fn get(&self) -> f64 {
        f64::from_bits(self.bits.load(Ordering::Acquire))
    }
}

impl Default for GlobalMin {
    fn default() -> Self {
        Self::new()
    }
}

/// 多路复用开关匹配规则（当信号属于 `m<N>` 分支时挂载）。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct MuxRule {
    pub switch_start_bit: u32,
    pub switch_bit_len: u32,
    pub switch_order: ByteOrder,
    /// 允许激活该信号的复用开关取值集合（普通 `m<N>` 为单值；`SG_MUL_VAL_` 可带多个区间）。
    pub ranges: Vec<(u64, u64)>,
}

impl MuxRule {
    #[inline]
    pub fn matches(&self, data: &[u8]) -> Result<bool, CoreError> {
        let raw = extract_bits(
            data,
            self.switch_start_bit,
            self.switch_bit_len,
            self.switch_order,
        )?;
        Ok(self.ranges.iter().any(|&(lo, hi)| raw >= lo && raw <= hi))
    }
}

/// 一个已编译的信号：位序、位宽、符号、数值类型、多路复用规则与线性换算参数全部预计算。
#[derive(Debug, Clone, PartialEq)]
pub struct SignalPlan {
    pub name: String,
    pub start_bit: u32,
    pub bit_len: u32,
    pub order: ByteOrder,
    pub is_signed: bool,
    pub value_type: SignalValueType,
    pub factor: f64,
    pub offset: f64,
    pub unit: String,
    pub min: Option<f64>,
    pub max: Option<f64>,
    /// 多路复用激活条件；普通信号与复用开关本身为 `None`。
    pub mux_rule: Option<MuxRule>,
    /// DBC `VAL_` 枚举值描述表（按值升序，供前端/报告可选展示）。
    pub enum_values: Vec<(i64, String)>,
    /// DBC `CM_ SG_` 信号注释（按需用于 AI v2 inspect `--fields comment`）。
    pub comment: Option<String>,
}

impl SignalPlan {
    /// 从一帧数据解出物理量（不检查多路复用，适合单元测试与非复用信号）。
    #[inline]
    pub fn decode(&self, data: &[u8]) -> Result<f64, CoreError> {
        let raw = extract_bits(data, self.start_bit, self.bit_len, self.order)?;
        Ok(decode_physical_typed(
            raw,
            self.bit_len,
            self.is_signed,
            self.value_type,
            self.factor,
            self.offset,
        ))
    }

    /// 完整解码（含多路复用判定）：复用分支未命中时返回 `Ok(None)`，绝不串台解码。
    #[inline]
    pub fn decode_opt(&self, data: &[u8]) -> Result<Option<f64>, CoreError> {
        if let Some(ref mux) = self.mux_rule {
            if !mux.matches(data)? {
                return Ok(None);
            }
        }
        self.decode(data).map(Some)
    }
}

/// Step 17：从一帧字节解出**单个信号**的纯函数（向后兼容接口）。
pub fn decode_signal_bytes(
    signal: &SignalPlan,
    dlc: u8,
    data: &[u8],
) -> Result<f64, CoreError> {
    let len = (dlc as usize).min(data.len());
    signal.decode(&data[..len])
}

/// 完整单信号解码：按 `dlc.min(data.len())` 切片并遵循多路复用规则（未激活分支返回 `Ok(None)`）。
#[inline]
pub fn decode_signal_bytes_opt(
    signal: &SignalPlan,
    dlc: u8,
    data: &[u8],
) -> Result<Option<f64>, CoreError> {
    let len = (dlc as usize).min(data.len());
    signal.decode_opt(&data[..len])
}

/// 一个已编译的报文：`channel` 恒为 1-based，`frame_id` 恒为归一化 raw id。
#[derive(Debug, Clone, PartialEq)]
pub struct MessagePlan {
    pub channel: u32,
    pub frame_id: u32,
    pub name: String,
    pub is_fd: bool,
    pub signals: Vec<SignalPlan>,
}

/// 进程级 DBC 解析缓存条目：跨 `scan` / `open_plot_session` / `convert` 零重复解析。
struct CachedDbc {
    dbc: Dbc,
    notes: Vec<String>,
}

type DbcCacheKey = (PathBuf, u64, u128);

fn dbc_cache() -> &'static Mutex<HashMap<DbcCacheKey, Arc<CachedDbc>>> {
    static CACHE: OnceLock<Mutex<HashMap<DbcCacheKey, Arc<CachedDbc>>>> = OnceLock::new();
    CACHE.get_or_init(|| Mutex::new(HashMap::new()))
}

fn load_or_parse_dbc(path: &Path) -> Result<Arc<CachedDbc>, (CoreError, Vec<String>)> {
    let cache_key = std::fs::metadata(path).ok().map(|meta| {
        let mtime = meta
            .modified()
            .ok()
            .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
            .map(|d| d.as_nanos())
            .unwrap_or(0);
        (path.to_path_buf(), meta.len(), mtime)
    });

    if let Some(ref key) = cache_key {
        let guard = dbc_cache().lock().unwrap_or_else(|e| e.into_inner());
        if let Some(hit) = guard.get(key) {
            return Ok(Arc::clone(hit));
        }
    }

    let raw = std::fs::read(path).map_err(|err| {
        (
            CoreError::dbc_parse(format!("读取 DBC 失败：{}（{err}）", path.display())),
            Vec::new(),
        )
    })?;

    let label = path
        .file_name()
        .and_then(|name| name.to_str())
        .map(str::to_string)
        .unwrap_or_else(|| path.display().to_string());

    let outcome = normalize_dbc_bytes(&raw, &label).map_err(|reason| {
        (
            CoreError::dbc_parse(format!("解析 DBC 失败：{}（{reason}）", path.display())),
            Vec::new(),
        )
    })?;
    let notes = outcome.notes;

    let dbc = Dbc::try_from(outcome.text.as_str()).map_err(|err| {
        let mut message = format!("解析 DBC 失败：{}（{err}）", path.display());
        if !notes.is_empty() {
            message.push_str(&format!("；规范化说明：{}", notes.join("；")));
        }
        (CoreError::dbc_parse(message), notes.clone())
    })?;

    let entry = Arc::new(CachedDbc { dbc, notes });
    if let Some(key) = cache_key {
        let mut guard = dbc_cache().lock().unwrap_or_else(|e| e.into_inner());
        if guard.len() >= MAX_DBC_CACHE_ENTRIES {
            guard.clear();
        }
        guard.insert(key, Arc::clone(&entry));
    }
    Ok(entry)
}

/// 预编译解码计划：`(channel_1based, frame_id)` → `MessagePlan`，O(1) 查找。
#[derive(Debug, Default, Clone)]
pub struct DecodePlan {
    map: HashMap<(u32, u32), MessagePlan>,
}

impl DecodePlan {
    pub fn build(
        dbc_by_channel: &BTreeMap<u32, PathBuf>,
        selected: &Selection,
    ) -> Result<Self, CoreError> {
        let (plan, errors, _notes) = Self::build_lenient(dbc_by_channel, selected);
        if let Some((channel, err)) = errors.into_iter().next() {
            return Err(CoreError::with_detail(
                err.code,
                format!("通道 {channel} 的 DBC 构建失败"),
                err.message,
            ));
        }
        Ok(plan)
    }

    /// 宽松构建：解析失败的通道记入返回的 `errors`，但不影响其它通道。
    pub fn build_lenient(
        dbc_by_channel: &BTreeMap<u32, PathBuf>,
        selected: &Selection,
    ) -> (
        Self,
        BTreeMap<u32, CoreError>,
        BTreeMap<u32, Vec<String>>,
    ) {
        let mut map: HashMap<(u32, u32), MessagePlan> = HashMap::new();
        let mut errors: BTreeMap<u32, CoreError> = BTreeMap::new();
        let mut notes_by_channel: BTreeMap<u32, Vec<String>> = BTreeMap::new();

        // 独立于 Rayon 全局池并行解析多个 DBC（避免被 BLF 扫描线程池阻塞，且多通道 DBC 并发加速）。
        let loaded_entries: Vec<(u32, Result<Arc<CachedDbc>, (CoreError, Vec<String>)>)> =
            if dbc_by_channel.len() <= 1 {
                dbc_by_channel
                    .iter()
                    .map(|(&ch, path)| (ch, load_or_parse_dbc(path)))
                    .collect()
            } else {
                std::thread::scope(|s| {
                    let handles: Vec<_> = dbc_by_channel
                        .iter()
                        .map(|(&ch, path)| s.spawn(move || (ch, load_or_parse_dbc(path))))
                        .collect();
                    handles
                        .into_iter()
                        .map(|h| {
                            h.join().unwrap_or_else(|_| {
                                (
                                    0,
                                    Err((
                                        CoreError::dbc_parse("DBC 并行解析线程异常退出"),
                                        Vec::new(),
                                    )),
                                )
                            })
                        })
                        .collect()
                })
            };

        for (channel, res) in loaded_entries {
            let cached = match res {
                Ok(cached) => cached,
                Err((err, notes)) => {
                    errors.insert(channel, err);
                    if !notes.is_empty() {
                        notes_by_channel.insert(channel, notes);
                    }
                    continue;
                }
            };
            let mut ch_notes = cached.notes.clone();
            let dbc = &cached.dbc;
            let enum_index = enum_values::EnumValueIndex::from_dbc(dbc);

            for msg in &dbc.messages {
                let Some(filter) = selected.resolve(channel, &msg.name) else {
                    continue;
                };

                // 查找该报文的复用开关信号（若存在），供所有 `m<N>` 信号共享判断。
                let mux_switch = msg
                    .signals
                    .iter()
                    .find(|s| s.multiplexer_indicator == MultiplexIndicator::Multiplexor);

                let mut used_sig_names: HashSet<String> = HashSet::new();
                let mut signals = Vec::new();
                for sig in &msg.signals {
                    if !filter.is_empty() && !filter.iter().any(|n| n == &sig.name) {
                        continue;
                    }
                    let mut plan = convert_signal(dbc, &enum_index, msg.id, sig, mux_switch);
                    // 预消歧：避免信号名为保留字 "timestamp" 或同报文内重名导致 Polars DuplicateError。
                    if plan.name == "timestamp" || used_sig_names.contains(&plan.name) {
                        let base = if plan.name == "timestamp" {
                            format!("{}_timestamp", msg.name)
                        } else {
                            plan.name.clone()
                        };
                        let mut candidate = base.clone();
                        let mut serial = 2u32;
                        while candidate == "timestamp" || used_sig_names.contains(&candidate) {
                            candidate = format!("{base}_{serial}");
                            serial += 1;
                        }
                        ch_notes.push(format!(
                            "报文「{}」内信号「{}」与保留名/同名冲突，已重命名为「{}」",
                            msg.name, plan.name, candidate
                        ));
                        plan.name = candidate;
                    }
                    used_sig_names.insert(plan.name.clone());
                    signals.push(plan);
                }

                let frame_id = msg.id.raw();
                if let Some(prev) = map.insert(
                    (channel, frame_id),
                    MessagePlan {
                        channel,
                        frame_id,
                        name: msg.name.clone(),
                        is_fd: msg.size > 8,
                        signals,
                    },
                ) {
                    ch_notes.push(format!(
                        "DBC 内重复定义了 CAN ID 0x{:X}（「{}」覆盖了「{}」）",
                        frame_id & 0x1FFF_FFFF,
                        msg.name,
                        prev.name
                    ));
                }
            }

            if !ch_notes.is_empty() {
                notes_by_channel.insert(channel, ch_notes);
            }
        }

        (Self { map }, errors, notes_by_channel)
    }

    /// 零 I/O 内存过滤：直接从全量 `DecodePlan` 按 `Selection` 裁剪，避免重复解析 DBC。
    pub fn filter(&self, selected: &Selection) -> Self {
        if selected.channels.is_empty() {
            return self.clone();
        }
        let mut map = HashMap::new();
        for (&(channel, frame_id), msg) in &self.map {
            let Some(filter) = selected.resolve(channel, &msg.name) else {
                continue;
            };
            let signals: Vec<SignalPlan> = msg
                .signals
                .iter()
                .filter(|sig| filter.is_empty() || filter.iter().any(|n| n == &sig.name))
                .cloned()
                .collect();
            map.insert(
                (channel, frame_id),
                MessagePlan {
                    channel: msg.channel,
                    frame_id: msg.frame_id,
                    name: msg.name.clone(),
                    is_fd: msg.is_fd,
                    signals,
                },
            );
        }
        Self { map }
    }

    #[inline]
    pub fn lookup(&self, channel: u32, frame_id: u32) -> Option<&MessagePlan> {
        self.map.get(&(channel, frame_id))
    }

    pub fn is_empty(&self) -> bool {
        self.map.is_empty()
    }

    pub fn messages(&self) -> impl Iterator<Item = &MessagePlan> {
        self.map.values()
    }

    /// 合并外部生成的通道/组解码计划（例如 INCA `.dat` MDF 3.x 通道组）。
    pub fn extend_messages(&mut self, messages: Vec<MessagePlan>) {
        for msg in messages {
            self.map.insert((msg.channel, msg.frame_id), msg);
        }
    }
}

/// 信号勾选结果：通道号(1-based) → 报文名 → 勾选的信号名列表。
#[derive(Debug, Clone, Default)]
pub struct Selection {
    pub channels: HashMap<u32, HashMap<String, Vec<String>>>,
}

impl Selection {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn resolve<'a>(&'a self, channel: u32, message: &str) -> Option<&'a [String]> {
        if self.channels.is_empty() {
            return Some(&[]);
        }
        let per_channel = self.channels.get(&channel)?;
        let signals = per_channel.get(message)?;
        Some(signals.as_slice())
    }
}

/// 单个 BLF 文件的只读扫描结果。
#[derive(Debug, Clone, Default)]
pub struct FileScan {
    pub path: String,
    pub size: u64,
    pub ok: bool,
    pub error: Option<String>,
    pub frame_counts: HashMap<(u32, u32), u64>,
    pub cycle_estimate: HashMap<(u32, u32), f64>,
    pub frame_is_fd: HashMap<(u32, u32), bool>,
    /// BLF 文件头墙钟 Unix 秒（若有效）。
    pub start_epoch: Option<f64>,
    /// 扫描到的最小帧时间戳（秒）。
    pub t_min: Option<f64>,
    /// 扫描到的最大帧时间戳（秒）。
    pub t_max: Option<f64>,
}

fn file_label(path: &Path) -> String {
    path.file_name()
        .and_then(|name| name.to_str())
        .map(str::to_string)
        .unwrap_or_else(|| path.to_string_lossy().to_string())
}

/// 扫描一个 BLF 文件（兼容旧签名，不可取消版）。
pub fn scan_file(path: &Path, plan: &DecodePlan, progress: &dyn Fn(Progress)) -> FileScan {
    let never = AtomicBool::new(false);
    scan_file_cancellable(path, plan, &never, progress)
}

/// 扫描一个 BLF 文件（支持显式 `AtomicBool` 取消、过滤错误/远程帧与非有限时间戳、O(1) 内存周期抽样）。
pub fn scan_file_cancellable(
    path: &Path,
    plan: &DecodePlan,
    cancel: &AtomicBool,
    progress: &dyn Fn(Progress),
) -> FileScan {
    scan_file_cancellable_with_bytes(path, plan, cancel, progress, &|_| {}, true)
}

/// 高速多核流水线扫描单个 BLF 文件（全核并行解压+并行聚合 + FxHashMap 单次查表 + 字节进度上报）。
pub fn scan_file_cancellable_with_bytes(
    path: &Path,
    _plan: &DecodePlan,
    cancel: &AtomicBool,
    progress: &dyn Fn(Progress),
    on_bytes: &(dyn Fn(u64) + Sync),
    parallel_decompress: bool,
) -> FileScan {
    let path_str = path.to_string_lossy().to_string();
    let label = file_label(path);
    let size = std::fs::metadata(path).map(|m| m.len()).unwrap_or(0);

    let mut frame_counts: HashMap<(u32, u32), u64> = HashMap::new();
    let mut frame_is_fd: HashMap<(u32, u32), bool> = HashMap::new();

    progress(Progress {
        phase: 1,
        stage: "scan".to_string(),
        done: 0,
        total: 1,
        file: Some(path_str.clone()),
        frames_done: 0,
        message: format!("正在扫描 {label}"),
    });

    if cancel.load(Ordering::Relaxed) {
        return FileScan {
            path: path_str,
            size,
            ok: false,
            error: Some(CoreError::cancelled("扫描已取消").to_string()),
            frame_counts,
            cycle_estimate: HashMap::new(),
            frame_is_fd,
            start_epoch: None,
            t_min: None,
            t_max: None,
        };
    }

    struct LocalIdAcc {
        count: u64,
        is_fd: bool,
        first_ts: f64,
        last_ts: f64,
        intervals: Vec<f64>,
    }
    struct ChunkScanOut {
        frames: u64,
        by_id: fast_blf::FxHashMap<(u32, u32), LocalIdAcc>,
    }

    const LOCAL_CYCLE_CAP: usize = 64;
    let mut merged: fast_blf::FxHashMap<(u32, u32), LocalIdAcc> = fast_blf::FxHashMap::default();
    let throttle = Duration::from_millis(50);
    let mut last_emit = Instant::now();
    let mut frames: u64 = 0;
    let mut emitted_first = false;
    let mut cancelled = false;
    let reported_bytes = AtomicU64::new(0);
    let track_bytes = |delta: u64| {
        reported_bytes.fetch_add(delta, Ordering::Relaxed);
        on_bytes(delta);
    };

    let abort_fn = || cancel.load(Ordering::Relaxed);
    let parse_chunk = |buf: &[u8], start_ts: f64, tail: &mut Vec<u8>| -> Result<(ChunkScanOut, Option<String>), ()> {
        let mut by_id: fast_blf::FxHashMap<(u32, u32), LocalIdAcc> = fast_blf::FxHashMap::default();
        let mut local_frames: u64 = 0;
        let perr = fast_blf::parse_buffer_frames::<()>(buf, start_ts, tail, &mut |msg| {
            if msg.is_error_frame || msg.is_remote_frame || !msg.timestamp.is_finite() {
                return Ok(());
            }
            let channel = msg.channel as u32 + 1;
            let frame_id = msg.arbitration_id | if msg.is_extended_id { 1 << 31 } else { 0 };
            let key = (channel, frame_id);
            let ts = msg.timestamp;
            match by_id.get_mut(&key) {
                Some(acc) => {
                    acc.count += 1;
                    acc.is_fd |= msg.is_fd;
                    if acc.intervals.len() < LOCAL_CYCLE_CAP {
                        let dt = ts - acc.last_ts;
                        if dt.is_finite() {
                            acc.intervals.push(dt);
                        }
                    }
                    acc.last_ts = ts;
                }
                None => {
                    by_id.insert(
                        key,
                        LocalIdAcc {
                            count: 1,
                            is_fd: msg.is_fd,
                            first_ts: ts,
                            last_ts: ts,
                            intervals: Vec::new(),
                        },
                    );
                }
            }
            local_frames += 1;
            Ok(())
        })?;
        Ok((ChunkScanOut { frames: local_frames, by_id }, perr))
    };

    let stream_res = fast_blf::stream_blf_parallel::<ChunkScanOut, ()>(
        path,
        parallel_decompress,
        &track_bytes,
        &abort_fn,
        &parse_chunk,
        |chunk| {
            frames += chunk.frames;
            for (key, local) in chunk.by_id {
                match merged.get_mut(&key) {
                    Some(acc) => {
                        acc.count += local.count;
                        acc.is_fd |= local.is_fd;
                        if acc.intervals.len() < MAX_CYCLE_SAMPLES {
                            let bridge_dt = local.first_ts - acc.last_ts;
                            if bridge_dt.is_finite() {
                                acc.intervals.push(bridge_dt);
                            }
                            let room = MAX_CYCLE_SAMPLES.saturating_sub(acc.intervals.len());
                            if room > 0 && !local.intervals.is_empty() {
                                acc.intervals
                                    .extend_from_slice(&local.intervals[..local.intervals.len().min(room)]);
                            }
                        }
                        acc.last_ts = local.last_ts;
                    }
                    None => {
                        merged.insert(key, local);
                    }
                }
            }
            if cancel.load(Ordering::Relaxed) {
                cancelled = true;
                return Err(());
            }
            if !emitted_first || last_emit.elapsed() >= throttle {
                emitted_first = true;
                last_emit = Instant::now();
                progress(Progress {
                    phase: 1,
                    stage: "scan".to_string(),
                    done: 0,
                    total: 1,
                    file: Some(path_str.clone()),
                    frames_done: frames,
                    message: format!("扫描中 {label}"),
                });
            }
            Ok(())
        },
    );

    // 补齐本文件剩余未上报字节，避免进度条停在 99%。
    let reported = reported_bytes.load(Ordering::Relaxed);
    if !cancelled && size > reported {
        on_bytes(size - reported);
    }

    let mut cycle_estimate: HashMap<(u32, u32), f64> = HashMap::with_capacity(merged.len());
    let mut scan_t_min = f64::INFINITY;
    let mut scan_t_max = f64::NEG_INFINITY;
    for (key, mut acc) in merged {
        frame_counts.insert(key, acc.count);
        frame_is_fd.insert(key, acc.is_fd);
        if acc.first_ts.is_finite() {
            scan_t_min = scan_t_min.min(acc.first_ts);
            scan_t_max = scan_t_max.max(acc.first_ts);
        }
        if acc.last_ts.is_finite() {
            scan_t_min = scan_t_min.min(acc.last_ts);
            scan_t_max = scan_t_max.max(acc.last_ts);
        }
        if let Some(med_s) = median(&mut acc.intervals) {
            cycle_estimate.insert(key, med_s * 1000.0);
        }
    }
    let start_epoch = read_file_timing(path)
        .wall
        .and_then(|w| w.epoch_micros())
        .map(|us| us as f64 / 1_000_000.0);
    let t_min = scan_t_min.is_finite().then_some(scan_t_min);
    let t_max = scan_t_max.is_finite().then_some(scan_t_max);

    let error = match stream_res {
        Ok(summary) => {
            if summary.aborted || cancelled {
                cancelled = true;
                Some(CoreError::cancelled("扫描已取消").to_string())
            } else {
                summary
                    .parse_error
                    .map(|err| CoreError::blf_parse(format!("BLF 解析失败：{err}")).to_string())
            }
        }
        Err(Ok(open_err)) => {
            progress(Progress {
                phase: 1,
                stage: "scan".to_string(),
                done: 1,
                total: 1,
                file: Some(path_str.clone()),
                frames_done: 0,
                message: format!("扫描失败 {label}"),
            });
            return FileScan {
                path: path_str,
                size,
                ok: false,
                error: Some(CoreError::blf_open(format!("无法打开 BLF 文件：{open_err}")).to_string()),
                frame_counts,
                cycle_estimate: HashMap::new(),
                frame_is_fd,
                start_epoch,
                t_min: None,
                t_max: None,
            };
        }
        Err(Err(())) => {
            cancelled = true;
            Some(CoreError::cancelled("扫描已取消").to_string())
        }
    };

    progress(Progress {
        phase: 1,
        stage: "scan".to_string(),
        done: 1,
        total: 1,
        file: Some(path_str.clone()),
        frames_done: frames,
        message: if cancelled {
            format!("已取消扫描 {label}")
        } else {
            format!("已扫描 {label}")
        },
    });

    FileScan {
        path: path_str,
        size,
        ok: error.is_none(),
        error,
        frame_counts,
        cycle_estimate,
        frame_is_fd,
        start_epoch,
        t_min,
        t_max,
    }
}

/// 帧 ID 归一化：`id | if is_extended_id { 1<<31 }`（与 `can_dbc::MessageId::raw()` 对齐）。
#[inline]
#[allow(dead_code)]
pub fn normalize_frame_id(msg: &blf_asc::Message) -> u32 {
    msg.arbitration_id.0 | if msg.is_extended_id { 1 << 31 } else { 0 }
}

/// 中位数（严格使用 `f64::total_cmp` 防止 NaN 触发 driftsort 总序 panic）。
fn median(samples: &mut [f64]) -> Option<f64> {
    if samples.len() < 2 {
        return None;
    }
    samples.sort_by(f64::total_cmp);
    let mid = samples.len() / 2;
    Some(if samples.len() % 2 == 0 {
        (samples[mid - 1] + samples[mid]) / 2.0
    } else {
        samples[mid]
    })
}

/// DBC 信号 → 预编译信号计划（含 `SIG_VALTYPE_` 浮点、多路复用规则与 `VAL_` 枚举值）。
fn convert_signal(
    dbc: &Dbc,
    enum_index: &enum_values::EnumValueIndex,
    message_id: can_dbc::MessageId,
    sig: &DbcSignal,
    mux_switch: Option<&DbcSignal>,
) -> SignalPlan {
    let order = match sig.byte_order {
        DbcByteOrder::LittleEndian => ByteOrder::Intel,
        DbcByteOrder::BigEndian => ByteOrder::Motorola,
    };
    let is_signed = matches!(sig.value_type, DbcValueType::Signed);
    let value_type = match dbc.extended_value_type_for_signal(message_id, &sig.name) {
        Some(SignalExtendedValueType::IEEEfloat32Bit) => SignalValueType::IeeeFloat32,
        Some(SignalExtendedValueType::IEEEdouble64bit) => SignalValueType::IeeeDouble64,
        _ => SignalValueType::Integer,
    };

    let min = numeric_to_f64(sig.min);
    let max = numeric_to_f64(sig.max);
    let (min, max) = if min == 0.0 && max == 0.0 {
        (None, None)
    } else {
        (Some(min), Some(max))
    };

    // 构建多路复用匹配规则（支持普通 `m<N>` 以及 `SG_MUL_VAL_` 扩展多区间）。
    let mux_rule = match sig.multiplexer_indicator {
        MultiplexIndicator::MultiplexedSignal(v)
        | MultiplexIndicator::MultiplexorAndMultiplexedSignal(v) => {
            // 优先查 SG_MUL_VAL_ 扩展多路复用定义，回退到标准单复用开关。
            let ext_entry = dbc
                .extended_multiplex
                .iter()
                .find(|em| em.message_id == message_id && em.signal_name == sig.name);
            let switch_sig = ext_entry
                .and_then(|em| {
                    dbc.messages
                        .iter()
                        .find(|m| m.id == message_id)
                        .and_then(|m| m.signals.iter().find(|s| s.name == em.multiplexor_signal_name))
                })
                .or(mux_switch);
            switch_sig.map(|sw| {
                let sw_order = match sw.byte_order {
                    DbcByteOrder::LittleEndian => ByteOrder::Intel,
                    DbcByteOrder::BigEndian => ByteOrder::Motorola,
                };
                let ranges = if let Some(em) = ext_entry {
                    if !em.mappings.is_empty() {
                        em.mappings.iter().map(|m| (m.min_value, m.max_value)).collect()
                    } else {
                        vec![(v, v)]
                    }
                } else {
                    vec![(v, v)]
                };
                MuxRule {
                    switch_start_bit: sw.start_bit as u32,
                    switch_bit_len: sw.size as u32,
                    switch_order: sw_order,
                    ranges,
                }
            })
        }
        MultiplexIndicator::Plain | MultiplexIndicator::Multiplexor => None,
    };

    let enum_values = enum_index.values_for_signal(message_id, &sig.name);
    let comment = dbc
        .signal_comment(message_id, &sig.name)
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty());

    SignalPlan {
        name: sig.name.clone(),
        start_bit: sig.start_bit as u32,
        bit_len: sig.size as u32,
        order,
        is_signed,
        value_type,
        factor: sig.factor,
        offset: sig.offset,
        unit: sig.unit.clone(),
        min,
        max,
        mux_rule,
        enum_values,
        comment,
    }
}

fn numeric_to_f64(value: NumericValue) -> f64 {
    match value {
        NumericValue::Uint(v) => v as f64,
        NumericValue::Int(v) => v as f64,
        NumericValue::Double(v) => v,
    }
}

// ---------------------------------------------------------------------------
// Step 2b：分片（shard）产出与登记
// ---------------------------------------------------------------------------

/// 单个表缓冲达到的行数上限：先到者触发 flush。
const FLUSH_ROWS: usize = 200_000;

/// 一张输出表的唯一标识：1-based 通道 + 归一化 `frame_id` + 报文名。
///
/// 引入 `frame_id` 彻底隔离同通道同名不同 ID 报文，防止列缓冲数组越界 panic。
#[derive(Debug, Clone, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub struct TableKey {
    pub channel: u32,
    pub message: String,
    pub frame_id: u32,
}

/// 一个已落盘的 Parquet 分片：路径 + 所属输入 BLF 文件 + 落盘时顺带记录的时间范围。
#[derive(Debug, Clone)]
pub struct ShardRef {
    pub path: PathBuf,
    pub file: PathBuf,
    /// 分片内原始时间戳最小值（秒），Phase 2 可零 I/O 直接估算边界。
    pub t_min: Option<f64>,
    /// 分片内原始时间戳最大值（秒）。
    pub t_max: Option<f64>,
}

/// 一张表在临时目录里的全部分片及其元信息。
#[derive(Debug, Clone)]
pub struct TableShards {
    pub name: String,
    pub channel: u32,
    pub message: String,
    pub signal_names: Vec<String>,
    pub shards: Vec<ShardRef>,
    pub rows: u64,
}

/// 单个文件的解码结果。
#[derive(Debug, Clone)]
pub struct FileStat {
    pub path: String,
    pub rows: u64,
    pub error: Option<String>,
    pub decode_errors: u64,
}

/// 文件名/表名清洗：保留安全字母数字（含中文等 Unicode 字母数字）与 `_`，其余替换成 `_`。
///
/// 相比旧版只留 ASCII（导致所有等长中文报文名变成 `____` 互相覆盖），保留安全 Unicode
/// 字母数字同时过滤全部 Windows 非法文件名字符（`<>:"/\|?*` 及控制字符）。
pub fn sanitize_identifier(raw: &str) -> String {
    let mut out = String::with_capacity(raw.len());
    for ch in raw.chars() {
        if ch.is_ascii_alphanumeric() || ch == '_' {
            out.push(ch);
        } else if !ch.is_ascii() && ch.is_alphanumeric() {
            out.push(ch);
        } else {
            out.push('_');
        }
    }
    if out.is_empty() {
        out.push('_');
    }
    out
}

/// 子表名：CAN 通道用 `Ch{channel}_{sanitized_message}`，INCA/MDF 通道用 `INCA_{sanitized_message}`。
pub fn table_name(channel: u32, message: &str) -> String {
    if channel == crate::mdf3::MDF_VIRTUAL_CHANNEL {
        format!("INCA_{}", sanitize_identifier(message))
    } else {
        format!("Ch{}_{}", channel, sanitize_identifier(message))
    }
}

static RUN_NONCE: AtomicU64 = AtomicU64::new(1);

/// 线程安全的分片登记处（每次任务在 `temp_dir` 下建独立 `run_<pid>_<nonce>` 子目录，多实例零踩踏）。
pub struct ShardSink {
    run_dir: PathBuf,
    inner: Mutex<ShardRegistry>,
    global_min: GlobalMin,
}

struct ShardRegistry {
    tables: BTreeMap<TableKey, TableShards>,
    next_part: u64,
}

impl ShardSink {
    pub fn new(temp_dir: impl Into<PathBuf>) -> Result<Self, CoreError> {
        let base = temp_dir.into();
        let pid = std::process::id();
        let nonce = RUN_NONCE.fetch_add(1, Ordering::Relaxed);
        let run_dir = base.join(format!("run_{pid}_{nonce}"));
        std::fs::create_dir_all(&run_dir).map_err(|err| {
            CoreError::export_failed(format!(
                "创建分片临时目录失败：{}（{err}）",
                run_dir.display()
            ))
        })?;
        Ok(Self {
            run_dir,
            inner: Mutex::new(ShardRegistry {
                tables: BTreeMap::new(),
                next_part: 0,
            }),
            global_min: GlobalMin::new(),
        })
    }

    /// 返回本次任务专属的独立运行临时目录（任务结束可直接整目录删除）。
    pub fn run_dir(&self) -> &Path {
        &self.run_dir
    }

    pub fn observe_timestamp(&self, timestamp: f64) {
        self.global_min.observe(timestamp);
    }

    pub fn global_min(&self) -> f64 {
        self.global_min.get()
    }

    fn reserve(&self, key: &TableKey) -> (PathBuf, String) {
        let mut guard = self.inner.lock().unwrap_or_else(|err| err.into_inner());
        let part = guard.next_part;
        guard.next_part += 1;
        let name = table_name(key.channel, &key.message);
        let path = self
            .run_dir
            .join(format!("s{part:06}_ch{}_{:X}.parquet", key.channel, key.frame_id));
        (path, name)
    }

    fn commit(
        &self,
        key: TableKey,
        file: PathBuf,
        name: String,
        signal_names: Vec<String>,
        path: PathBuf,
        rows: u64,
        t_min: Option<f64>,
        t_max: Option<f64>,
    ) {
        let channel = key.channel;
        let message = key.message.clone();
        let mut guard = self.inner.lock().unwrap_or_else(|err| err.into_inner());
        let entry = guard.tables.entry(key).or_insert_with(|| TableShards {
            name,
            channel,
            message,
            signal_names,
            shards: Vec::new(),
            rows: 0,
        });
        entry.shards.push(ShardRef {
            path,
            file,
            t_min,
            t_max,
        });
        entry.rows += rows;
    }

    pub fn tables_snapshot(&self) -> BTreeMap<TableKey, TableShards> {
        let guard = self.inner.lock().unwrap_or_else(|err| err.into_inner());
        guard.tables.clone()
    }

    pub fn into_tables(self) -> BTreeMap<TableKey, TableShards> {
        self.inner
            .into_inner()
            .unwrap_or_else(|err| err.into_inner())
            .tables
    }

    pub fn shard_paths(&self) -> Vec<PathBuf> {
        let guard = self.inner.lock().unwrap_or_else(|err| err.into_inner());
        guard
            .tables
            .values()
            .flat_map(|table| table.shards.iter().map(|shard| shard.path.clone()))
            .collect()
    }

    /// 兼容版非空列 flush。
    pub fn flush_table(
        &self,
        key: &TableKey,
        file: &Path,
        signal_names: &[String],
        timestamps: &mut Vec<f64>,
        columns: &mut [Vec<f64>],
    ) -> Result<(), CoreError> {
        if timestamps.is_empty() {
            return Ok(());
        }
        let rows = timestamps.len() as u64;
        let (t_min, t_max) = slice_min_max(timestamps);
        let (path, name) = self.reserve(key);

        let ts = std::mem::take(timestamps);
        let mut cols: Vec<Column> = Vec::with_capacity(1 + signal_names.len());
        cols.push(Column::from(Series::from_vec("timestamp".into(), ts)));
        for (idx, col_name) in signal_names.iter().enumerate() {
            let values = std::mem::take(&mut columns[idx]);
            cols.push(Column::from(Series::from_vec(
                col_name.as_str().into(),
                values,
            )));
        }
        let mut df = DataFrame::new_infer_height(cols).map_err(|err| {
            CoreError::export_failed(format!("组装分片 DataFrame 失败（{name}）：{err}"))
        })?;

        if let Err(err) = write_parquet(&mut df, &path) {
            let _ = std::fs::remove_file(&path);
            return Err(err);
        }
        self.commit(
            key.clone(),
            file.to_path_buf(),
            name,
            signal_names.to_vec(),
            path,
            rows,
            t_min,
            t_max,
        );

        timestamps.clear();
        for column in columns {
            column.clear();
        }
        Ok(())
    }

    /// 支持可空列（多路复用分支未命中 / 合法短帧高字节信号）的 flush。
    fn flush_buffer(&self, file: &Path, buffer: &mut TableBuffer) -> Result<(), CoreError> {
        if buffer.timestamps.is_empty() {
            return Ok(());
        }
        let rows = buffer.timestamps.len() as u64;
        let (t_min, t_max) = slice_min_max(&buffer.timestamps);
        let (path, name) = self.reserve(&buffer.key);

        let ts = std::mem::take(&mut buffer.timestamps);
        let mut cols: Vec<Column> = Vec::with_capacity(1 + buffer.signal_names.len());
        cols.push(Column::from(Series::from_vec("timestamp".into(), ts)));
        for (idx, col_name) in buffer.signal_names.iter().enumerate() {
            let series = match &mut buffer.columns[idx] {
                ColBuf::Dense(vec) => {
                    let values = std::mem::take(vec);
                    Series::from_vec(col_name.as_str().into(), values)
                }
                ColBuf::Nullable(vec) => {
                    let values = std::mem::take(vec);
                    Series::new(col_name.as_str().into(), values)
                }
            };
            cols.push(Column::from(series));
        }

        let mut df = DataFrame::new_infer_height(cols).map_err(|err| {
            CoreError::export_failed(format!("组装分片 DataFrame 失败（{name}）：{err}"))
        })?;

        if let Err(err) = write_parquet(&mut df, &path) {
            let _ = std::fs::remove_file(&path);
            return Err(err);
        }
        self.commit(
            buffer.key.clone(),
            file.to_path_buf(),
            name,
            buffer.signal_names.clone(),
            path,
            rows,
            t_min,
            t_max,
        );
        Ok(())
    }

    /// 支持可空 `Vec<Option<f64>>` 列的公开 flush（供 INCA `.dat` / MDF 3.x 流式解码写分片）。
    pub fn flush_nullable_table(
        &self,
        key: &TableKey,
        file: &Path,
        signal_names: &[String],
        timestamps: &mut Vec<f64>,
        columns: &mut [Vec<Option<f64>>],
    ) -> Result<(), CoreError> {
        if timestamps.is_empty() {
            return Ok(());
        }
        let rows = timestamps.len() as u64;
        let (t_min, t_max) = slice_min_max(timestamps);
        let (path, name) = self.reserve(key);

        let ts = std::mem::take(timestamps);
        let mut cols: Vec<Column> = Vec::with_capacity(1 + signal_names.len());
        cols.push(Column::from(Series::from_vec("timestamp".into(), ts)));
        for (idx, col_name) in signal_names.iter().enumerate() {
            let values = std::mem::take(&mut columns[idx]);
            cols.push(Column::from(Series::new(col_name.as_str().into(), values)));
        }
        let mut df = DataFrame::new_infer_height(cols).map_err(|err| {
            CoreError::export_failed(format!("组装分片 DataFrame 失败（{name}）：{err}"))
        })?;
        if let Err(err) = write_parquet(&mut df, &path) {
            let _ = std::fs::remove_file(&path);
            return Err(err);
        }
        self.commit(
            key.clone(),
            file.to_path_buf(),
            name,
            signal_names.to_vec(),
            path,
            rows,
            t_min,
            t_max,
        );
        timestamps.clear();
        for c in columns {
            c.clear();
        }
        Ok(())
    }
}

/// 将单个 INCA `.dat`（MDF 3.x）文件按 `DecodePlan` 中属于 `MDF_VIRTUAL_CHANNEL` 的组流式解码落分片。
pub fn process_mdf3_file_cancellable<F>(
    path: &Path,
    plan: &DecodePlan,
    sink: &ShardSink,
    mem_budget_bytes: usize,
    cancel: &AtomicBool,
    on_progress: &F,
) -> Result<FileStat, CoreError>
where
    F: Fn(Progress),
{
    let mdf = crate::mdf3::Mdf3File::open(path)?;
    let file_name = path
        .file_name()
        .map(|s| s.to_string_lossy().to_string())
        .unwrap_or_else(|| path.to_string_lossy().to_string());
    let mut total_rows = 0u64;

    // 找出本文件中匹配 plan 的 MDF 通道组
    let mdf_plans: Vec<&MessagePlan> = plan
        .messages()
        .filter(|m| m.channel == crate::mdf3::MDF_VIRTUAL_CHANNEL && !m.signals.is_empty())
        .collect();

    on_progress(Progress {
        phase: 1,
        stage: "decode".to_string(),
        done: 0,
        total: 1,
        file: Some(file_name.clone()),
        frames_done: 0,
        message: format!("解码 {file_name}"),
    });

    for msg_plan in mdf_plans {
        if cancel.load(Ordering::Relaxed) {
            return Err(CoreError::cancelled("已取消：用户在解码阶段取消了任务"));
        }
        let Some(group) = mdf.groups.iter().find(|g| g.group_name == msg_plan.name) else {
            continue;
        };
        let mut sig_names: Vec<String> = Vec::with_capacity(msg_plan.signals.len());
        let mut sig_indices: Vec<usize> = Vec::with_capacity(msg_plan.signals.len());
        for sp in &msg_plan.signals {
            if let Some(idx) = group.channels.iter().position(|c| c.name == sp.name) {
                sig_names.push(sp.name.clone());
                sig_indices.push(idx);
            }
        }
        if sig_indices.is_empty() {
            continue;
        }
        let key = TableKey {
            channel: msg_plan.channel,
            frame_id: msg_plan.frame_id,
            message: msg_plan.name.clone(),
        };
        let bytes_per_row = (1 + sig_names.len()) * 16;
        let flush_rows = (mem_budget_bytes / bytes_per_row.max(16)).clamp(4096, 131_072);
        let mut ts_buf: Vec<f64> = Vec::with_capacity(flush_rows.min(16384));
        let mut col_bufs: Vec<Vec<Option<f64>>> = (0..sig_names.len())
            .map(|_| Vec::with_capacity(flush_rows.min(16384)))
            .collect();

        mdf.stream_group_signals(group, &sig_indices, cancel, &|_| {}, |times, cols| {
            for &t in times {
                sink.observe_timestamp(t);
            }
            ts_buf.extend_from_slice(times);
            for (ci, col) in cols.iter().enumerate() {
                col_bufs[ci].extend_from_slice(col);
            }
            total_rows += times.len() as u64;
            if ts_buf.len() >= flush_rows {
                sink.flush_nullable_table(&key, path, &sig_names, &mut ts_buf, &mut col_bufs)?;
                on_progress(Progress {
                    phase: 1,
                    stage: "decode".to_string(),
                    done: 0,
                    total: 1,
                    file: Some(file_name.clone()),
                    frames_done: total_rows,
                    message: format!("解码 {file_name}"),
                });
            }
            Ok(())
        })?;
        if !ts_buf.is_empty() {
            sink.flush_nullable_table(&key, path, &sig_names, &mut ts_buf, &mut col_bufs)?;
        }
    }

    on_progress(Progress {
        phase: 1,
        stage: "decode".to_string(),
        done: 1,
        total: 1,
        file: Some(file_name.clone()),
        frames_done: total_rows,
        message: format!("完成 {file_name}"),
    });

    Ok(FileStat {
        path: path.to_string_lossy().to_string(),
        rows: total_rows,
        error: None,
        decode_errors: 0,
    })
}

fn slice_min_max(ts: &[f64]) -> (Option<f64>, Option<f64>) {
    let mut lo = f64::INFINITY;
    let mut hi = f64::NEG_INFINITY;
    for &v in ts {
        if v.is_finite() {
            if v < lo {
                lo = v;
            }
            if v > hi {
                hi = v;
            }
        }
    }
    if lo.is_finite() && hi.is_finite() {
        (Some(lo), Some(hi))
    } else {
        (None, None)
    }
}

/// 短命临时分片写盘：LZ4Raw（比 Zstd 3 快数倍）+ 关闭内部并行（消除双 rayon 池超订）+ 关闭无用统计信息。
fn write_parquet(df: &mut DataFrame, path: &Path) -> Result<(), CoreError> {
    let file = File::create(path).map_err(|err| {
        CoreError::export_failed(format!("创建 Parquet 分片失败：{}（{err}）", path.display()))
    })?;
    ParquetWriter::new(file)
        .with_compression(ParquetCompression::Lz4Raw)
        .set_parallel(false)
        .with_statistics(StatisticsOptions::empty())
        .finish(df)
        .map_err(|err| {
            CoreError::export_failed(format!("写入 Parquet 分片失败：{}（{err}）", path.display()))
        })?;
    Ok(())
}

/// 列缓冲：常规报文走紧凑 `Dense(Vec<f64>)`，遇多路复用未命中或合法短帧自动无缝升级 `Nullable`。
enum ColBuf {
    Dense(Vec<f64>),
    Nullable(Vec<Option<f64>>),
}

impl ColBuf {
    #[inline]
    fn push(&mut self, value: Option<f64>) {
        match self {
            ColBuf::Dense(vec) => {
                if let Some(v) = value {
                    vec.push(v);
                } else {
                    let mut nullable: Vec<Option<f64>> = Vec::with_capacity(vec.len() + 1);
                    nullable.extend(vec.iter().copied().map(Some));
                    nullable.push(None);
                    *self = ColBuf::Nullable(nullable);
                }
            }
            ColBuf::Nullable(vec) => vec.push(value),
        }
    }

    #[inline]
    fn extend_from(&mut self, other: ColBuf) {
        match (self, other) {
            (ColBuf::Dense(dst), ColBuf::Dense(src)) => dst.extend_from_slice(&src),
            (ColBuf::Nullable(dst), ColBuf::Nullable(src)) => dst.extend_from_slice(&src),
            (ColBuf::Nullable(dst), ColBuf::Dense(src)) => {
                dst.reserve(src.len());
                dst.extend(src.into_iter().map(Some));
            }
            (slot @ ColBuf::Dense(_), ColBuf::Nullable(src)) => {
                let ColBuf::Dense(existing) = std::mem::replace(slot, ColBuf::Dense(Vec::new()))
                else {
                    unreachable!()
                };
                let mut nullable = Vec::with_capacity(existing.len() + src.len());
                nullable.extend(existing.into_iter().map(Some));
                nullable.extend_from_slice(&src);
                *slot = ColBuf::Nullable(nullable);
            }
        }
    }

    #[inline]
    fn estimated_bytes(&self) -> usize {
        match self {
            ColBuf::Dense(vec) => vec.capacity().saturating_mul(std::mem::size_of::<f64>()),
            ColBuf::Nullable(vec) => vec
                .capacity()
                .saturating_mul(std::mem::size_of::<Option<f64>>()),
        }
    }
}

/// 单文件内的列缓冲（缓存 `TableKey`，热路径零 String 分配）。
struct TableBuffer {
    key: TableKey,
    signal_names: Vec<String>,
    timestamps: Vec<f64>,
    columns: Vec<ColBuf>,
}

impl TableBuffer {
    fn new(plan: &MessagePlan) -> Self {
        let key = TableKey {
            channel: plan.channel,
            message: plan.name.clone(),
            frame_id: plan.frame_id,
        };
        let signal_names = plan.signals.iter().map(|sig| sig.name.clone()).collect();
        let columns = plan
            .signals
            .iter()
            .map(|sig| {
                if sig.mux_rule.is_some() {
                    ColBuf::Nullable(Vec::new())
                } else {
                    ColBuf::Dense(Vec::new())
                }
            })
            .collect();
        Self {
            key,
            signal_names,
            timestamps: Vec::new(),
            columns,
        }
    }

    fn estimated_bytes(&self) -> usize {
        let ts_bytes = self
            .timestamps
            .capacity()
            .saturating_mul(std::mem::size_of::<f64>());
        let col_bytes: usize = self.columns.iter().map(ColBuf::estimated_bytes).sum();
        ts_bytes.saturating_add(col_bytes)
    }
}

/// 解码一个 BLF 文件（兼容旧签名，不可取消版）。
pub fn process_file(
    path: &Path,
    plan: &DecodePlan,
    sink: &ShardSink,
    mem_budget: usize,
    progress: &dyn Fn(Progress),
) -> Result<FileStat, CoreError> {
    let never = AtomicBool::new(false);
    process_file_cancellable(path, plan, sink, mem_budget, &never, progress)
}

/// 解码一个 BLF 文件（兼容接口，默认启用容器级多核并行）。
pub fn process_file_cancellable(
    path: &Path,
    plan: &DecodePlan,
    sink: &ShardSink,
    mem_budget: usize,
    cancel: &AtomicBool,
    progress: &dyn Fn(Progress),
) -> Result<FileStat, CoreError> {
    process_file_cancellable_with_bytes(path, plan, sink, mem_budget, cancel, progress, &|_| {}, true)
}

/// 高速多核流水线解码单个 BLF 文件（支持字节进度、即时取消、多路复用/IEEE 浮点/短帧与内存预算）。
#[allow(clippy::too_many_arguments)]
pub fn process_file_cancellable_with_bytes(
    path: &Path,
    plan: &DecodePlan,
    sink: &ShardSink,
    mem_budget: usize,
    cancel: &AtomicBool,
    progress: &dyn Fn(Progress),
    on_bytes: &(dyn Fn(u64) + Sync),
    parallel_containers: bool,
) -> Result<FileStat, CoreError> {
    process_file_with_progress_policy(
        path,
        plan,
        sink,
        mem_budget,
        cancel,
        &|payload, _| progress(payload),
        on_bytes,
        parallel_containers,
        false,
    )
}

#[allow(clippy::too_many_arguments)]
pub(crate) fn process_file_with_progress_policy(
    path: &Path,
    plan: &DecodePlan,
    sink: &ShardSink,
    mem_budget: usize,
    cancel: &AtomicBool,
    dispatch_progress: &dyn Fn(Progress, Dispatch),
    on_bytes: &(dyn Fn(u64) + Sync),
    parallel_containers: bool,
    milestones: bool,
) -> Result<FileStat, CoreError> {
    let path_str = path.to_string_lossy().to_string();
    let label = file_label(path);
    let progress = |payload| dispatch_progress(payload, Dispatch::Timed);

    progress(Progress {
        phase: 1,
        stage: "decode".to_string(),
        done: 0,
        total: 1,
        file: Some(path_str.clone()),
        frames_done: 0,
        message: format!("正在解码 {label}"),
    });

    if cancel.load(Ordering::Relaxed) {
        return Err(CoreError::cancelled("转换已取消"));
    }

    struct LocalMsgChunk {
        key: (u32, u32),
        timestamps: Vec<f64>,
        columns: Vec<ColBuf>,
    }

    struct DecodedChunk {
        local_min: f64,
        decode_errors: u64,
        rows: u64,
        tables: Vec<LocalMsgChunk>,
    }

    let abort_fn = || cancel.load(Ordering::Relaxed);
    let parse_chunk = |buf: &[u8],
                       start_ts: f64,
                       tail: &mut Vec<u8>|
     -> Result<(DecodedChunk, Option<String>), CoreError> {
        let mut local_min = f64::INFINITY;
        let mut local_decode_errors: u64 = 0;
        let mut local_rows: u64 = 0;
        let mut tables: Vec<LocalMsgChunk> = Vec::new();
        let mut slot_map: fast_blf::FxHashMap<(u32, u32), usize> = fast_blf::FxHashMap::default();
        let mut decoded_scratch: Vec<Option<f64>> = Vec::with_capacity(32);

        let perr = fast_blf::parse_buffer_frames::<CoreError>(buf, start_ts, tail, &mut |msg| {
            if msg.is_error_frame || msg.is_remote_frame || !msg.timestamp.is_finite() {
                return Ok(());
            }
            if msg.timestamp < local_min {
                local_min = msg.timestamp;
            }
            let channel = msg.channel as u32 + 1;
            let frame_id = msg.arbitration_id | if msg.is_extended_id { 1 << 31 } else { 0 };
            let Some(message_plan) = plan.lookup(channel, frame_id) else {
                return Ok(());
            };
            let payload_len = (msg.dlc as usize).min(msg.data.len());
            let payload = &msg.data[..payload_len];

            decoded_scratch.clear();
            let mut any_decoded = false;
            let mut any_error = false;
            for signal in &message_plan.signals {
                match signal.decode_opt(payload) {
                    Ok(Some(value)) => {
                        decoded_scratch.push(Some(value));
                        any_decoded = true;
                    }
                    Ok(None) => {
                        decoded_scratch.push(None);
                    }
                    Err(_) => {
                        decoded_scratch.push(None);
                        any_error = true;
                    }
                }
            }
            if any_error {
                local_decode_errors += 1;
                if !any_decoded {
                    return Ok(());
                }
            }
            let key = (channel, frame_id);
            let slot = match slot_map.get(&key) {
                Some(&s) => s,
                None => {
                    let s = tables.len();
                    let ncols = message_plan.signals.len();
                    tables.push(LocalMsgChunk {
                        key,
                        timestamps: Vec::with_capacity(64),
                        columns: (0..ncols)
                            .map(|_| ColBuf::Dense(Vec::with_capacity(64)))
                            .collect(),
                    });
                    slot_map.insert(key, s);
                    s
                }
            };
            let tbl = &mut tables[slot];
            tbl.timestamps.push(msg.timestamp);
            for (idx, value) in decoded_scratch.iter().copied().enumerate() {
                tbl.columns[idx].push(value);
            }
            local_rows += 1;
            Ok(())
        })?;
        Ok((
            DecodedChunk {
                local_min,
                decode_errors: local_decode_errors,
                rows: local_rows,
                tables,
            },
            perr,
        ))
    };

    let mut buffers: HashMap<(u32, u32), TableBuffer> = HashMap::new();
    let mut decode_progress = DecodeProgress::new(milestones);
    let mut rows: u64 = 0;
    let mut decode_errors: u64 = 0;
    let mut local_min = f64::INFINITY;
    let effective_budget = mem_budget.max(1);
    let file_size = std::fs::metadata(path).map(|m| m.len()).unwrap_or(0);
    let reported_bytes = AtomicU64::new(0);
    let track_bytes = |delta: u64| {
        reported_bytes.fetch_add(delta, Ordering::Relaxed);
        on_bytes(delta);
    };

    let stream_res = fast_blf::stream_blf_parallel::<DecodedChunk, CoreError>(
        path,
        parallel_containers,
        &track_bytes,
        &abort_fn,
        &parse_chunk,
        |chunk| {
            if cancel.load(Ordering::Relaxed) {
                return Err(CoreError::cancelled("转换已取消"));
            }
            if chunk.local_min < local_min {
                local_min = chunk.local_min;
            }
            decode_errors = decode_errors.saturating_add(chunk.decode_errors);
            rows = rows.saturating_add(chunk.rows);

            for tbl in chunk.tables {
                if tbl.timestamps.is_empty() {
                    continue;
                }
                let Some(message_plan) = plan.lookup(tbl.key.0, tbl.key.1) else {
                    continue;
                };
                let buffer = buffers
                    .entry(tbl.key)
                    .or_insert_with(|| TableBuffer::new(message_plan));
                buffer.timestamps.extend_from_slice(&tbl.timestamps);
                for (idx, col) in tbl.columns.into_iter().enumerate() {
                    buffer.columns[idx].extend_from(col);
                }
                if buffer.timestamps.len() >= FLUSH_ROWS {
                    sink.flush_buffer(path, buffer)?;
                }
            }

            let total_bytes: usize = buffers.values().map(TableBuffer::estimated_bytes).sum();
            if total_bytes >= effective_budget {
                if let Some((&largest_key, _)) = buffers
                    .iter()
                    .filter(|(_, b)| !b.timestamps.is_empty())
                    .max_by_key(|(_, b)| b.estimated_bytes())
                {
                    if let Some(largest) = buffers.get_mut(&largest_key) {
                        sink.flush_buffer(path, largest)?;
                    }
                }
            }

            if let Some(dispatch) = decode_progress.sample_chunk(rows, chunk.rows, Instant::now()) {
                dispatch_progress(
                    Progress {
                        phase: 1,
                        stage: "decode".to_string(),
                        done: 0,
                        total: 1,
                        file: Some(path_str.clone()),
                        frames_done: rows,
                        message: format!("解码中 {label}"),
                    },
                    dispatch,
                );
            }
            Ok(())
        },
    );

    let parse_error = match stream_res {
        Ok(summary) => {
            if summary.aborted || cancel.load(Ordering::Relaxed) {
                return Err(CoreError::cancelled("转换已取消"));
            }
            summary
                .parse_error
                .map(|err| CoreError::blf_parse(format_blf_parse_error(err)).to_string())
        }
        Err(Ok(open_err)) => {
            progress(Progress {
                phase: 1,
                stage: "decode".to_string(),
                done: 1,
                total: 1,
                file: Some(path_str.clone()),
                frames_done: 0,
                message: format!("解码失败 {label}"),
            });
            return Err(CoreError::blf_open(format!(
                "无法打开 BLF 文件：{}（{open_err}）",
                path.display()
            )));
        }
        Err(Err(core_err)) => return Err(core_err),
    };

    if local_min.is_finite() {
        sink.observe_timestamp(local_min);
    }

    for buffer in buffers.values_mut() {
        if cancel.load(Ordering::Relaxed) {
            return Err(CoreError::cancelled("转换已取消"));
        }
        sink.flush_buffer(path, buffer)?;
    }

    let reported = reported_bytes.load(Ordering::Relaxed);
    if file_size > reported {
        on_bytes(file_size - reported);
    }

    let error = parse_error;

    progress(Progress {
        phase: 1,
        stage: "decode".to_string(),
        done: 1,
        total: 1,
        file: Some(path_str.clone()),
        frames_done: rows,
        message: format!("已解码 {label}"),
    });

    Ok(FileStat {
        path: path_str,
        rows,
        error,
        decode_errors,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use blf_asc::{BlfWriter, Message};
    use std::fs;

    const DBC_CH1: &str = r#"VERSION ""

BO_ 291 VehSpd: 8 Vector__XXX
 SG_ Spd : 0|16@1+ (0.01,0) [0|0] "km/h" Vector__XXX
 SG_ SpdValid : 16|1@1+ (1,0) [0|0] "" Vector__XXX

BO_ 418 BattTemp: 8 Vector__XXX
 SG_ Temp1 : 7|8@0- (1,0) [0|0] "degC" Vector__XXX
 SG_ Temp2 : 4|12@0+ (1,0) [0|0] "" Vector__XXX
"#;

    const DBC_CH2: &str = r#"VERSION ""

BO_ 512 Insulation: 8 Vector__XXX
 SG_ Res : 0|32@1+ (1,0) [0|0] "Ohm" Vector__XXX
"#;

    fn write_dbc(dir: &Path, name: &str, text: &str) -> PathBuf {
        let path = dir.join(name);
        fs::write(&path, text).expect("写入 DBC 测试文件");
        path
    }

    fn ch1_map(dir: &Path) -> BTreeMap<u32, PathBuf> {
        let mut map = BTreeMap::new();
        map.insert(1, write_dbc(dir, "ch1.dbc", DBC_CH1));
        map
    }

    fn both_map(dir: &Path) -> BTreeMap<u32, PathBuf> {
        let mut map = ch1_map(dir);
        map.insert(2, write_dbc(dir, "ch2.dbc", DBC_CH2));
        map
    }

    fn push_frame(
        writer: &mut BlfWriter,
        channel0: u16,
        id: u32,
        timestamp: f64,
        data: [u8; 8],
    ) {
        let mut msg = Message::default();
        msg.timestamp = timestamp;
        msg.arbitration_id = id.into();
        msg.is_extended_id = false;
        msg.is_fd = false;
        msg.channel = channel0;
        msg.dlc = 8;
        msg.data = data.into();
        writer.on_message_received(&msg).expect("写入合成帧");
    }

    fn make_blf(path: &Path) {
        let mut writer = BlfWriter::create(path).expect("创建合成 BLF");
        for i in 0..500 {
            let mut data = [0u8; 8];
            data[0] = (i & 0xFF) as u8;
            data[1] = ((i >> 8) & 0xFF) as u8;
            push_frame(&mut writer, 0, 0x123, i as f64 * 0.01, data);
        }
        for i in 0..50 {
            push_frame(&mut writer, 0, 0x1A2, i as f64 * 0.1, [0u8; 8]);
        }
        for i in 0..5 {
            push_frame(&mut writer, 1, 0x200, i as f64 * 1.0, [0u8; 8]);
        }
        writer.finish().expect("完成合成 BLF");
    }

    #[test]
    fn case01_plan_builds_three_messages_and_lookup_is_isolated() {
        let dir = tempfile::tempdir().expect("临时目录");
        let map = both_map(dir.path());
        let plan = DecodePlan::build(&map, &Selection::default()).expect("构建解码计划");

        assert_eq!(plan.messages().count(), 3, "Ch1 两个 + Ch2 一个");
        assert!(plan.lookup(1, 0x123).is_some());
        assert!(plan.lookup(1, 0x1A2).is_some());
        assert!(plan.lookup(2, 0x200).is_some());
        assert!(plan.lookup(1, 0x123 | (1 << 31)).is_none());
        assert!(plan.lookup(2, 0x123).is_none());
    }

    #[test]
    fn case02_scan_frame_counts_use_1based_channel() {
        let dir = tempfile::tempdir().expect("临时目录");
        let map = both_map(dir.path());
        let plan = DecodePlan::build(&map, &Selection::default()).expect("构建解码计划");
        let blf = dir.path().join("synthetic.blf");
        make_blf(&blf);

        let scanned = scan_file(&blf, &plan, &|_p| {});
        assert!(scanned.ok, "扫描应成功：{:?}", scanned.error);
        assert_eq!(scanned.frame_counts.get(&(1, 0x123)).copied(), Some(500));
        assert_eq!(scanned.frame_counts.get(&(1, 0x1A2)).copied(), Some(50));
        assert_eq!(scanned.frame_counts.get(&(2, 0x200)).copied(), Some(5));
    }

    #[test]
    fn case03_cycle_estimate_is_median_interval() {
        let dir = tempfile::tempdir().expect("临时目录");
        let map = both_map(dir.path());
        let plan = DecodePlan::build(&map, &Selection::default()).expect("构建解码计划");
        let blf = dir.path().join("synthetic.blf");
        make_blf(&blf);

        let scanned = scan_file(&blf, &plan, &|_p| {});
        let vehspd = scanned.cycle_estimate.get(&(1, 0x123)).copied().expect("VehSpd 周期");
        let batt = scanned.cycle_estimate.get(&(1, 0x1A2)).copied().expect("BattTemp 周期");
        let ins = scanned.cycle_estimate.get(&(2, 0x200)).copied().expect("Insulation 周期");
        assert!((vehspd - 10.0).abs() < 1e-6, "VehSpd cycle={vehspd}");
        assert!((batt - 100.0).abs() < 1e-6, "BattTemp cycle={batt}");
        assert!((ins - 1000.0).abs() < 1e-6, "Insulation cycle={ins}");
    }

    #[test]
    fn case04_motorola_signed_decodes_to_minus_ten() {
        let dir = tempfile::tempdir().expect("临时目录");
        let map = ch1_map(dir.path());
        let plan = DecodePlan::build(&map, &Selection::default()).expect("构建解码计划");
        let batt = plan.lookup(1, 0x1A2).expect("BattTemp 计划");
        let temp1 = batt.signals.iter().find(|s| s.name == "Temp1").expect("Temp1 信号");
        let value = temp1.decode(&[0xF6, 0x00, 0, 0, 0, 0, 0, 0]).expect("解码 Temp1");
        assert!((value - (-10.0)).abs() < 1e-9, "Temp1={value}");
    }

    #[test]
    fn case05a_scan_counts_frames_even_without_dbc_binding() {
        let dir = tempfile::tempdir().expect("临时目录");
        let map = ch1_map(dir.path());
        let plan = DecodePlan::build(&map, &Selection::default()).expect("构建解码计划");
        let blf = dir.path().join("synthetic.blf");
        make_blf(&blf);

        let scanned = scan_file(&blf, &plan, &|_p| {});
        assert!(scanned.frame_counts.contains_key(&(1, 0x123)));
        assert!(scanned.frame_counts.contains_key(&(1, 0x1A2)));
        assert!(scanned.frame_counts.contains_key(&(2, 0x200)));
        assert_eq!(scanned.frame_counts.get(&(2, 0x200)).copied(), Some(5));
    }

    #[test]
    fn case05b_plan_only_contains_selected_messages() {
        let dir = tempfile::tempdir().expect("临时目录");
        let map = both_map(dir.path());

        let mut selection = Selection::default();
        let mut ch1 = HashMap::new();
        ch1.insert("VehSpd".to_string(), Vec::<String>::new());
        selection.channels.insert(1, ch1);

        let plan = DecodePlan::build(&map, &selection).expect("构建解码计划");
        assert_eq!(plan.messages().count(), 1, "只勾选 VehSpd 时计划里只能有 1 项");
        assert!(plan.lookup(1, 0x123).is_some());
        assert!(plan.lookup(1, 0x1A2).is_none());
        assert!(plan.lookup(2, 0x200).is_none());
    }

    #[test]
    fn case06_scan_progress_is_throttled() {
        use std::sync::atomic::{AtomicUsize, Ordering};

        let dir = tempfile::tempdir().expect("临时目录");
        let map = ch1_map(dir.path());
        let plan = DecodePlan::build(&map, &Selection::default()).expect("构建解码计划");
        let blf = dir.path().join("synthetic.blf");
        make_blf(&blf);

        let calls = AtomicUsize::new(0);
        let scanned = scan_file(&blf, &plan, &|_p| {
            calls.fetch_add(1, Ordering::Relaxed);
        });
        assert!(scanned.ok);
        let n = calls.load(Ordering::Relaxed);
        assert!((1..100).contains(&n), "回调次数应被节流，实际 {n}");
    }

    #[test]
    fn case07_multiplexed_and_ieee_float_signals_decode_accurately() {
        let dir = tempfile::tempdir().expect("临时目录");
        let dbc_text = r#"VERSION ""

BO_ 300 BmsMux: 8 Vector__XXX
 SG_ MuxSel M : 0|8@1+ (1,0) [0|255] "" Vector__XXX
 SG_ CellA m0 : 8|16@1+ (0.01,0) [0|655] "V" Vector__XXX
 SG_ CellB m1 : 8|16@1+ (0.01,0) [0|655] "V" Vector__XXX
 SG_ TempF : 32|32@1- (1,0) [0|0] "C" Vector__XXX

SIG_VALTYPE_ 300 TempF : 1;
"#;
        let mut map = BTreeMap::new();
        map.insert(1, write_dbc(dir.path(), "mux_float.dbc", dbc_text));
        let plan = DecodePlan::build(&map, &Selection::default()).expect("构建复用+浮点计划");
        let msg = plan.lookup(1, 300).expect("BmsMux");

        let cell_a = msg.signals.iter().find(|s| s.name == "CellA").unwrap();
        let cell_b = msg.signals.iter().find(|s| s.name == "CellB").unwrap();
        let temp_f = msg.signals.iter().find(|s| s.name == "TempF").unwrap();
        assert_eq!(temp_f.value_type, SignalValueType::IeeeFloat32);

        // mux=0, payload[1..3]=350 (3.50V), payload[4..8]=25.5f32
        let mut frame0 = [0u8; 8];
        frame0[0] = 0;
        frame0[1..3].copy_from_slice(&350u16.to_le_bytes());
        frame0[4..8].copy_from_slice(&25.5f32.to_le_bytes());

        assert_eq!(cell_a.decode_opt(&frame0).unwrap(), Some(3.5));
        assert_eq!(cell_b.decode_opt(&frame0).unwrap(), None);
        assert!((temp_f.decode_opt(&frame0).unwrap().unwrap() - 25.5).abs() < 1e-6);

        // mux=1, payload[1..3]=412 (4.12V)
        let mut frame1 = frame0;
        frame1[0] = 1;
        frame1[1..3].copy_from_slice(&412u16.to_le_bytes());
        assert_eq!(cell_a.decode_opt(&frame1).unwrap(), None);
        assert_eq!(cell_b.decode_opt(&frame1).unwrap(), Some(4.12));
    }
}
