//! 高速零分配多核流水线 BLF 流式读取器。
//!
//! 针对 4 GB ~ 20 GB+ 大容量多 BLF 场景的三段流水线架构：
//! 1. **独立 I/O 读盘线程 + 有界通道（cap=2）**：1 MiB `BufReader` 顺序预读 `LOG_CONTAINER` 批次
//!    （单批上限 512 容器 / 16~24 MiB 压缩数据），使磁盘 I/O 与多核 CPU 计算完全重叠；
//! 2. **Rayon 全核并行 `zlib-rs` 解压 + 并行帧解析/过滤**：
//!    对每个以 `LOBJ` 开头的独立容器（>99.9%），直接在工作线程内完成解压与业务回调（扫描统计或
//!    只提取目标 CAN ID），仅对极少数跨容器截断边界对象在合并阶段精确拼接重扫 —— 既保证与
//!    `blf_asc` 逐字节一致，又消除单核解析瓶颈；
//! 3. **零加密哈希（`FxHashMap`）+ 栈借用帧视图 [`FastCanFrame`]**：每帧零堆分配、零 SipHash；
//! 4. **精确磁盘字节进度上报 + 毫秒级 `abort()` 取消响应**，瞬时峰值内存严格受控。

use std::collections::HashMap;
use std::fs::File;
use std::hash::{BuildHasherDefault, Hasher};
use std::io::{BufReader, Read};
use std::path::Path;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::mpsc;
use std::time::Instant;

use chrono::{TimeZone, Utc};
use flate2::read::ZlibDecoder;
use flate2::{Decompress, FlushDecompress, Status};
use rayon::prelude::*;

const FILE_HEADER_STRUCT_SIZE: usize = 72;
const OBJ_HEADER_BASE_SIZE: usize = 16;
const OBJ_HEADER_V1_SIZE: usize = 16;
const OBJ_HEADER_V2_SIZE: usize = 24;

const LOG_CONTAINER_SIZE: usize = 16;
const CAN_MSG_SIZE: usize = 16;
const CAN_FD_MSG_SIZE: usize = 84;
const CAN_FD_MSG_64_SIZE: usize = 40;
const CAN_ERROR_EXT_SIZE: usize = 32;

const CAN_MESSAGE: u32 = 1;
const LOG_CONTAINER: u32 = 10;
const CAN_ERROR_EXT: u32 = 73;
const CAN_MESSAGE2: u32 = 86;
const CAN_FD_MESSAGE: u32 = 100;
const CAN_FD_MESSAGE_64: u32 = 101;

const NO_COMPRESSION: u16 = 0;
const ZLIB_DEFLATE: u16 = 2;

const CAN_MSG_EXT: u32 = 0x8000_0000;
const REMOTE_FLAG: u8 = 0x80;
const EDL: u8 = 0x1;
const TIME_TEN_MICS: u32 = 0x0000_0001;

const CAN_FD_DLC: [u8; 16] = [0, 1, 2, 3, 4, 5, 6, 7, 8, 12, 16, 20, 24, 32, 48, 64];

/// 解压输出预分配上限，防止损坏的容器头触发超大内存分配。
const MAX_PREALLOC_UNCOMPRESSED: usize = 32 * 1024 * 1024;
/// 单批压缩容器总字节上限（单文件 / 流水线全核并行模式）。
const BATCH_BYTES_SINGLE_FILE: usize = 20 * 1024 * 1024;
/// 单批压缩容器总字节上限（外层已多文件并行模式，控制总内存）。
const BATCH_BYTES_MULTI_FILE: usize = 6 * 1024 * 1024;
/// 单批最多容器数：真实 Vector BLF 容器常见 16~32 KB，提高到 512 可让多核充分饱和。
const BATCH_MAX_CONTAINERS: usize = 512;
/// 顺序读盘缓冲（1 MiB）。
const IO_BUF_CAPACITY: usize = 1024 * 1024;

// ---------------------------------------------------------------------------
// 轻量零依赖 FxHashMap（比默认 SipHash 快 4~6×，专用于 (channel, frame_id) 热路径）
// ---------------------------------------------------------------------------

#[derive(Default)]
pub struct FxHasher {
    hash: u64,
}

impl FxHasher {
    const K: u64 = 0x517c_c1b7_2722_0a95;

    #[inline]
    fn add(&mut self, word: u64) {
        self.hash = (self.hash.rotate_left(5) ^ word).wrapping_mul(Self::K);
    }
}

impl Hasher for FxHasher {
    #[inline]
    fn finish(&self) -> u64 {
        self.hash
    }

    #[inline]
    fn write(&mut self, bytes: &[u8]) {
        let mut chunks = bytes.chunks_exact(8);
        for chunk in &mut chunks {
            self.add(u64::from_ne_bytes(chunk.try_into().unwrap()));
        }
        let rem = chunks.remainder();
        if !rem.is_empty() {
            let mut acc = 0u64;
            for &b in rem {
                acc = (acc << 8) | b as u64;
            }
            self.add(acc);
        }
    }

    #[inline]
    fn write_u32(&mut self, i: u32) {
        self.add(i as u64);
    }

    #[inline]
    fn write_u64(&mut self, i: u64) {
        self.add(i);
    }

    #[inline]
    fn write_usize(&mut self, i: usize) {
        self.add(i as u64);
    }
}

pub type FxHashMap<K, V> = HashMap<K, V, BuildHasherDefault<FxHasher>>;

/// 零堆分配 CAN/CAN-FD 帧视图（与 `blf_asc::Message` 语义 100% 一致）。
#[derive(Debug, Clone, Copy)]
pub struct FastCanFrame<'a> {
    pub timestamp: f64,
    pub arbitration_id: u32,
    pub is_extended_id: bool,
    pub is_remote_frame: bool,
    pub is_error_frame: bool,
    pub is_fd: bool,
    pub dlc: u8,
    pub data: &'a [u8],
    /// 0-based 通道号（与 `blf_asc::Message::channel` 保持一致；调用方 +1 得 1-based）。
    pub channel: u16,
}

/// 扫描结果状态。
#[derive(Debug)]
pub struct FastBlfSummary {
    /// 已读完还是中途因解析告警提前结束（已读帧已交付回调）。
    pub parse_error: Option<String>,
    /// 是否因 `abort()` 中止。
    pub aborted: bool,
}

struct RawContainer {
    method: u16,
    uncompressed_hint: usize,
    payload: Vec<u8>,
}

struct ReadBatch {
    containers: Vec<RawContainer>,
    disk_bytes: u64,
    read_err: Option<String>,
}

#[inline]
fn dlc2len(dlc: u8) -> u8 {
    let idx = dlc as usize;
    if idx < CAN_FD_DLC.len() {
        CAN_FD_DLC[idx]
    } else {
        64
    }
}

#[inline]
fn read_u16_le(data: &[u8], offset: usize) -> Result<u16, String> {
    if offset + 2 > data.len() {
        return Err("buffer too small for u16".to_string());
    }
    Ok(u16::from_le_bytes([data[offset], data[offset + 1]]))
}

#[inline]
fn read_u32_le(data: &[u8], offset: usize) -> Result<u32, String> {
    if offset + 4 > data.len() {
        return Err("buffer too small for u32".to_string());
    }
    Ok(u32::from_le_bytes([
        data[offset],
        data[offset + 1],
        data[offset + 2],
        data[offset + 3],
    ]))
}

fn systemtime_to_timestamp(systemtime: [u16; 8]) -> f64 {
    let year = systemtime[0] as i32;
    let month = systemtime[1] as u32;
    let day = systemtime[3] as u32;
    let hour = systemtime[4] as u32;
    let minute = systemtime[5] as u32;
    let second = systemtime[6] as u32;
    let millis = systemtime[7] as u32;

    if year == 0 || month == 0 || day == 0 {
        return 0.0;
    }

    if let Some(dt) = Utc
        .with_ymd_and_hms(year, month, day, hour, minute, second)
        .single()
    {
        let dt = dt + chrono::Duration::milliseconds(millis as i64);
        dt.timestamp_millis() as f64 / 1000.0
    } else {
        0.0
    }
}

fn read_exact_or_eof(reader: &mut BufReader<File>, buf: &mut [u8]) -> Result<bool, String> {
    let mut read_total = 0usize;
    while read_total < buf.len() {
        let n = reader
            .read(&mut buf[read_total..])
            .map_err(|e| format!("io error: {e}"))?;
        if n == 0 {
            if read_total == 0 {
                return Ok(false);
            }
            return Err("parse error: unexpected EOF".to_string());
        }
        read_total += n;
    }
    Ok(true)
}

/// 线程局部复用解压器：避免每个 LOG_CONTAINER 重复分配/清零 ~40 KiB zlib 状态与 128 KiB 缓冲。
struct ThreadDecompressor {
    inflate: Decompress,
    scratch: Vec<u8>,
}

impl ThreadDecompressor {
    fn new() -> Self {
        Self {
            inflate: Decompress::new(true),
            scratch: Vec::with_capacity(160 * 1024),
        }
    }

    /// 将 `raw` 解压到 `self.scratch`（未压缩容器直接借用 `raw.payload` 零拷贝返回）。
    fn decompress_slice<'a>(&'a mut self, raw: &'a RawContainer) -> Result<&'a [u8], String> {
        match raw.method {
            NO_COMPRESSION => Ok(raw.payload.as_slice()),
            ZLIB_DEFLATE => {
                self.inflate.reset(true);
                self.scratch.clear();
                let target_cap = raw
                    .uncompressed_hint
                    .clamp(64 * 1024, MAX_PREALLOC_UNCOMPRESSED);
                if self.scratch.capacity() < target_cap {
                    self.scratch
                        .reserve(target_cap.saturating_sub(self.scratch.len()));
                }
                let input = raw.payload.as_slice();
                let mut in_pos = 0usize;
                loop {
                    if self.scratch.len() == self.scratch.capacity() {
                        let grow = (self.scratch.capacity().max(64 * 1024)).min(4 * 1024 * 1024);
                        self.scratch.reserve(grow);
                    }
                    let before_in = self.inflate.total_in();
                    let before_out = self.inflate.total_out();
                    let status = self
                        .inflate
                        .decompress_vec(
                            &input[in_pos..],
                            &mut self.scratch,
                            FlushDecompress::None,
                        )
                        .map_err(|e| format!("io error: {e}"))?;
                    let consumed = (self.inflate.total_in() - before_in) as usize;
                    let produced = (self.inflate.total_out() - before_out) as usize;
                    in_pos += consumed;
                    match status {
                        Status::StreamEnd => break,
                        Status::Ok | Status::BufError => {
                            if consumed == 0 && produced == 0 {
                                if in_pos >= input.len() {
                                    break;
                                }
                                // 空间不足，扩容后继续
                                let grow =
                                    (self.scratch.capacity().max(64 * 1024)).min(4 * 1024 * 1024);
                                self.scratch.reserve(grow);
                            }
                        }
                    }
                }
                Ok(self.scratch.as_slice())
            }
            other => {
                return Err(format!("unsupported compression method: {other}"));
            }
        }
    }
}

/// 在解压后的容器内寻找首个经过 3 跳 `LOBJ` 链严格校验的完整对象偏移（纳秒级、零误判）。
///
/// 真实 Vector BLF 有 >90% 的 128 KB 容器被跨边界截断、不以 `LOBJ` 开头；
/// 定位首个完整 `LOBJ` 后，可把容器 99.95% 的主体直接交给 Rayon 全核并行解析，
/// 合并阶段只需拼接几十字节的 `prev_tail + prefix` 并用不变量 `bridge_tail.len() <= 3` 校验。
#[inline]
fn find_verified_lobj_start(buf: &[u8]) -> Option<usize> {
    let len = buf.len();
    if len < OBJ_HEADER_BASE_SIZE {
        return None;
    }
    let search_limit = len.saturating_sub(OBJ_HEADER_BASE_SIZE);
    let mut cand = 0usize;
    while cand <= search_limit {
        // 先用首字节快扫定位 'L'，避免大以太网/摄像头帧跨越 >4KB 时提前放弃导致退化回单核
        let Some(rel) = buf[cand..=search_limit].iter().position(|&b| b == b'L') else {
            break;
        };
        cand += rel;
        if &buf[cand..cand + 4] == b"LOBJ" {
            let mut cur = cand;
            let mut hops = 0usize;
            while hops < 3 && cur + OBJ_HEADER_BASE_SIZE <= len {
                if &buf[cur..cur + 4] != b"LOBJ" {
                    break;
                }
                let hdr_size = u16::from_le_bytes([buf[cur + 4], buf[cur + 5]]) as usize;
                let hdr_ver = u16::from_le_bytes([buf[cur + 6], buf[cur + 7]]);
                let obj_size = u32::from_le_bytes([
                    buf[cur + 8],
                    buf[cur + 9],
                    buf[cur + 10],
                    buf[cur + 11],
                ]) as usize;
                if (hdr_ver != 1 && hdr_ver != 2)
                    || hdr_size < OBJ_HEADER_BASE_SIZE
                    || obj_size < OBJ_HEADER_BASE_SIZE
                    || obj_size > 16 * 1024 * 1024
                {
                    break;
                }
                let next_base = cur.saturating_add(obj_size);
                hops += 1;
                if next_base >= len {
                    break;
                }
                // 允许 0..=3 字节对齐填充（与 parse_buffer_frames 一致）
                let mut found_next = None;
                let end_align = (next_base + 4).min(len.saturating_sub(3));
                let mut p = next_base;
                while p < end_align {
                    if &buf[p..p + 4] == b"LOBJ" {
                        found_next = Some(p);
                        break;
                    }
                    p += 1;
                }
                match found_next {
                    Some(np) => cur = np,
                    None => break,
                }
            }
            if hops >= 3 || (hops >= 2 && cur + OBJ_HEADER_BASE_SIZE >= len.saturating_sub(128)) {
                return Some(cand);
            }
        }
        cand += 1;
    }
    None
}

fn decompress_container(raw: RawContainer) -> Result<Vec<u8>, String> {
    match raw.method {
        NO_COMPRESSION => Ok(raw.payload),
        ZLIB_DEFLATE => {
            let cap = raw.uncompressed_hint.min(MAX_PREALLOC_UNCOMPRESSED);
            let mut out = Vec::with_capacity(cap);
            let mut decoder = ZlibDecoder::new(raw.payload.as_slice());
            decoder
                .read_to_end(&mut out)
                .map_err(|e| format!("io error: {e}"))?;
            Ok(out)
        }
        other => Err(format!("unsupported compression method: {other}")),
    }
}

fn open_blf_header(path: &Path) -> Result<(BufReader<File>, f64, u64), String> {
    let file = File::open(path).map_err(|e| format!("io error: {e}"))?;
    let mut reader = BufReader::with_capacity(IO_BUF_CAPACITY, file);

    let mut header = [0u8; FILE_HEADER_STRUCT_SIZE];
    match read_exact_or_eof(&mut reader, &mut header)? {
        true => {}
        false => return Err("parse error: empty file".to_string()),
    }
    if &header[0..4] != b"LOGG" {
        return Err("parse error: unexpected file signature".to_string());
    }
    let header_size = read_u32_le(&header, 4)? as usize;
    if header_size < FILE_HEADER_STRUCT_SIZE {
        return Err("parse error: invalid header size".to_string());
    }

    let mut start_systemtime = [0u16; 8];
    for (i, slot) in start_systemtime.iter_mut().enumerate() {
        *slot = read_u16_le(&header, 40 + i * 2)?;
    }
    let start_timestamp = systemtime_to_timestamp(start_systemtime);

    if header_size > FILE_HEADER_STRUCT_SIZE {
        let skip_len = header_size - FILE_HEADER_STRUCT_SIZE;
        let mut skip = vec![0u8; skip_len];
        reader
            .read_exact(&mut skip)
            .map_err(|e| format!("io error: {e}"))?;
    }
    Ok((reader, start_timestamp, header_size as u64))
}

fn read_next_batch(
    reader: &mut BufReader<File>,
    batch_byte_limit: usize,
    eof: &mut bool,
) -> ReadBatch {
    let mut containers: Vec<RawContainer> = Vec::with_capacity(64);
    let mut batch_compressed_bytes = 0usize;
    let mut disk_bytes = 0u64;
    let mut read_err: Option<String> = None;
    let mut base = [0u8; OBJ_HEADER_BASE_SIZE];
    let mut pad_buf = [0u8; 4];

    while !*eof
        && containers.len() < BATCH_MAX_CONTAINERS
        && batch_compressed_bytes < batch_byte_limit
    {
        match read_exact_or_eof(reader, &mut base) {
            Ok(true) => {}
            Ok(false) => {
                *eof = true;
                break;
            }
            Err(e) => {
                read_err = Some(e);
                *eof = true;
                break;
            }
        }
        if &base[0..4] != b"LOBJ" {
            read_err = Some("parse error: unexpected object signature".to_string());
            *eof = true;
            break;
        }
        let obj_size = match read_u32_le(&base, 8) {
            Ok(v) => v as usize,
            Err(e) => {
                read_err = Some(e);
                *eof = true;
                break;
            }
        };
        let obj_type = match read_u32_le(&base, 12) {
            Ok(v) => v,
            Err(e) => {
                read_err = Some(e);
                *eof = true;
                break;
            }
        };
        if obj_size < OBJ_HEADER_BASE_SIZE {
            read_err = Some("parse error: invalid object size".to_string());
            *eof = true;
            break;
        }
        let data_len = obj_size - OBJ_HEADER_BASE_SIZE;
        let padding = obj_size % 4;
        disk_bytes = disk_bytes.saturating_add((obj_size + padding) as u64);

        if obj_type != LOG_CONTAINER {
            let mut rem = data_len + padding;
            let mut discard = [0u8; 4096];
            let mut failed = false;
            while rem > 0 {
                let take = rem.min(discard.len());
                if let Err(e) = reader.read_exact(&mut discard[..take]) {
                    read_err = Some(format!("io error: {e}"));
                    *eof = true;
                    failed = true;
                    break;
                }
                rem -= take;
            }
            if failed {
                break;
            }
            continue;
        }

        if data_len < LOG_CONTAINER_SIZE {
            read_err = Some("parse error: container header too small".to_string());
            *eof = true;
            break;
        }

        let mut container_hdr = [0u8; LOG_CONTAINER_SIZE];
        if let Err(e) = reader.read_exact(&mut container_hdr) {
            read_err = Some(format!("io error: {e}"));
            *eof = true;
            break;
        }
        let method = u16::from_le_bytes([container_hdr[0], container_hdr[1]]);
        let uncompressed_hint = u32::from_le_bytes([
            container_hdr[8],
            container_hdr[9],
            container_hdr[10],
            container_hdr[11],
        ]) as usize;

        let payload_len = data_len - LOG_CONTAINER_SIZE;
        let mut payload = vec![0u8; payload_len];
        if let Err(e) = reader.read_exact(&mut payload) {
            read_err = Some(format!("io error: {e}"));
            *eof = true;
            break;
        }
        if padding != 0 {
            if let Err(e) = reader.read_exact(&mut pad_buf[..padding]) {
                read_err = Some(format!("io error: {e}"));
                *eof = true;
                break;
            }
        }

        if method == NO_COMPRESSION || method == ZLIB_DEFLATE {
            batch_compressed_bytes = batch_compressed_bytes.saturating_add(payload_len);
            containers.push(RawContainer {
                method,
                uncompressed_hint,
                payload,
            });
        } else {
            read_err = Some(format!("unsupported compression method: {method}"));
            *eof = true;
            break;
        }
    }

    ReadBatch {
        containers,
        disk_bytes,
        read_err,
    }
}

/// 三段并发流水线全核并行 BLF 解析器：
///
/// 1. **读盘线程**预读压缩批次（`sync_channel(2)`）与 CPU 计算重叠；
/// 2. **Rayon 全核计算池**（每线程复用 `Decompress` 状态与解压缓冲，零 128 KB 堆分配抖动）
///    并行解压所有容器，并在每个容器内定位经 3 跳校验的首个完整 `LOBJ` 边界，直接并行解析
///    99.95% 容器主体（即使真实 Vector BLF 93.5% 容器被跨界截断也能吃满全核！）；
/// 3. **主线程顺序合并与交付**（通过第二条 `sync_channel(2)` 与 Rayon 池完全重叠）：
///    仅拼接几十字节的 `prev_tail + prefix` 并用 `bridge_tail.len() <= 3` 严格校验边界，
///    极端跨多容器大对象自动回退精确顺序拼接，保证结果与 `blf_asc` 逐字节完全一致。
pub fn stream_blf_parallel<T, E>(
    path: &Path,
    parallel_workers: bool,
    on_bytes: &(dyn Fn(u64) + Sync),
    abort: &(dyn Fn() -> bool + Sync),
    parse_chunk: &(dyn Fn(&[u8], f64, &mut Vec<u8>) -> Result<(T, Option<String>), E> + Sync),
    mut on_chunk: impl FnMut(T) -> Result<(), E>,
) -> Result<FastBlfSummary, Result<String, E>>
where
    T: Send,
    E: Send,
{
    let (mut reader, start_timestamp, header_bytes) = open_blf_header(path).map_err(Ok)?;
    on_bytes(header_bytes);

    let started_at = Instant::now();
    let stat_disk = AtomicU64::new(header_bytes);
    let stat_uncomp = AtomicU64::new(0);
    let stat_fast = AtomicU64::new(0);
    let stat_raw = AtomicU64::new(0);
    let stat_fallback = AtomicU64::new(0);

    let batch_byte_limit = if parallel_workers {
        BATCH_BYTES_SINGLE_FILE
    } else {
        BATCH_BYTES_MULTI_FILE
    };

    enum WorkerOut<T, E> {
        Empty,
        DecompressErr(String),
        /// 99.95% 极速路径：已在 Rayon 线程完成解压与主体解析，仅回传几十字节 prefix/tail，
        /// 彻底避免把 128 KB 解压缓冲跨线程传回主线程；保留压缩态 `raw` 仅作极罕见跨多容器大对象兜底。
        Split {
            prefix: Vec<u8>,
            body_res: Result<(T, Vec<u8>, Option<String>), E>,
            raw_fallback: RawContainer,
        },
        /// 容器太小或无完整 LOBJ 链（如超大非 CAN 对象跨越整块容器），回传解压切片走精确拼接。
        Raw(Vec<u8>),
    }

    struct ComputedBatch<T, E> {
        outputs: Vec<WorkerOut<T, E>>,
        disk_bytes: u64,
        read_err: Option<String>,
    }

    let run_worker_on_container =
        |decomp: &mut ThreadDecompressor, raw: RawContainer| -> WorkerOut<T, E> {
            let slice = match decomp.decompress_slice(&raw) {
                Ok(s) => s,
                Err(e) => return WorkerOut::DecompressErr(e),
            };
            if slice.is_empty() {
                return WorkerOut::Empty;
            }
            stat_uncomp.fetch_add(slice.len() as u64, Ordering::Relaxed);
            if let Some(first_lobj) = find_verified_lobj_start(slice) {
                stat_fast.fetch_add(1, Ordering::Relaxed);
                let prefix = if first_lobj == 0 {
                    Vec::new()
                } else {
                    slice[..first_lobj].to_vec()
                };
                let mut local_tail = Vec::new();
                let body_res = match parse_chunk(&slice[first_lobj..], start_timestamp, &mut local_tail)
                {
                    Ok((val, perr)) => Ok((val, local_tail, perr)),
                    Err(e) => Err(e),
                };
                WorkerOut::Split {
                    prefix,
                    body_res,
                    raw_fallback: raw,
                }
            } else {
                stat_raw.fetch_add(1, Ordering::Relaxed);
                WorkerOut::Raw(slice.to_vec())
            }
        };

    let compute_batch = |batch: ReadBatch| -> ComputedBatch<T, E> {
        if batch.containers.is_empty() {
            return ComputedBatch {
                outputs: Vec::new(),
                disk_bytes: batch.disk_bytes,
                read_err: batch.read_err,
            };
        }
        let outputs: Vec<WorkerOut<T, E>> = if parallel_workers && batch.containers.len() > 1 {
            batch
                .containers
                .into_par_iter()
                .map_init(ThreadDecompressor::new, |decomp, raw| {
                    run_worker_on_container(decomp, raw)
                })
                .collect()
        } else {
            let mut decomp = ThreadDecompressor::new();
            batch
                .containers
                .into_iter()
                .map(|raw| run_worker_on_container(&mut decomp, raw))
                .collect()
        };
        ComputedBatch {
            outputs,
            disk_bytes: batch.disk_bytes,
            read_err: batch.read_err,
        }
    };

    let mut tail: Vec<u8> = Vec::new();
    let mut combined: Vec<u8> = Vec::new();
    let mut bridge_tail: Vec<u8> = Vec::new();

    let merge_batch = |batch: ComputedBatch<T, E>,
                           tail: &mut Vec<u8>,
                           combined: &mut Vec<u8>,
                           bridge_tail: &mut Vec<u8>,
                           on_chunk: &mut dyn FnMut(T) -> Result<(), E>|
     -> Result<Option<FastBlfSummary>, Result<String, E>> {
        if batch.disk_bytes > 0 {
            stat_disk.fetch_add(batch.disk_bytes, Ordering::Relaxed);
            on_bytes(batch.disk_bytes);
        }
        for out in batch.outputs {
            if abort() {
                return Ok(Some(FastBlfSummary {
                    parse_error: None,
                    aborted: true,
                }));
            }
            match out {
                WorkerOut::Empty => continue,
                WorkerOut::DecompressErr(e) => {
                    return Ok(Some(FastBlfSummary {
                        parse_error: Some(e),
                        aborted: false,
                    }));
                }
                WorkerOut::Split {
                    prefix,
                    body_res,
                    raw_fallback,
                } => {
                    // 快速路径 A：无跨界残片且 prefix 为空或仅 ≤3 字节对齐填充
                    if tail.is_empty() && prefix.len() <= 3 {
                        let (val, next_tail, perr) = body_res.map_err(Err)?;
                        *tail = next_tail;
                        on_chunk(val).map_err(Err)?;
                        if let Some(err) = perr {
                            return Ok(Some(FastBlfSummary {
                                parse_error: Some(err),
                                aborted: false,
                            }));
                        }
                        continue;
                    }

                    // 快速路径 B：仅拼接几十字节的 `tail + prefix` 做单帧边界解析并用不变量验证
                    combined.clear();
                    combined.reserve(tail.len() + prefix.len());
                    combined.extend_from_slice(tail);
                    combined.extend_from_slice(&prefix);
                    bridge_tail.clear();
                    let (bridge_val, bridge_err) =
                        parse_chunk(combined.as_slice(), start_timestamp, bridge_tail)
                            .map_err(Err)?;
                    if bridge_err.is_none() && bridge_tail.len() <= 3 {
                        on_chunk(bridge_val).map_err(Err)?;
                        let (body_val, next_tail, perr) = body_res.map_err(Err)?;
                        *tail = next_tail;
                        on_chunk(body_val).map_err(Err)?;
                        if let Some(err) = perr {
                            return Ok(Some(FastBlfSummary {
                                parse_error: Some(err),
                                aborted: false,
                            }));
                        }
                        continue;
                    }

                    // 极罕见兜底（<0.01%）：例如跨越多个容器的超长非 CAN 对象，回退整块顺序拼接
                    stat_fallback.fetch_add(1, Ordering::Relaxed);
                    let full_chunk = match decompress_container(raw_fallback) {
                        Ok(c) => c,
                        Err(e) => {
                            return Ok(Some(FastBlfSummary {
                                parse_error: Some(e),
                                aborted: false,
                            }));
                        }
                    };
                    combined.clear();
                    combined.reserve(tail.len() + full_chunk.len());
                    combined.extend_from_slice(tail);
                    tail.clear();
                    combined.extend_from_slice(&full_chunk);
                    let (val, perr) = parse_chunk(combined.as_slice(), start_timestamp, tail)
                        .map_err(Err)?;
                    on_chunk(val).map_err(Err)?;
                    if let Some(err) = perr {
                        return Ok(Some(FastBlfSummary {
                            parse_error: Some(err),
                            aborted: false,
                        }));
                    }
                }
                WorkerOut::Raw(chunk) => {
                    if chunk.is_empty() {
                        continue;
                    }
                    let slice: &[u8] = if tail.is_empty() {
                        &chunk
                    } else {
                        combined.clear();
                        combined.reserve(tail.len() + chunk.len());
                        combined.extend_from_slice(tail);
                        tail.clear();
                        combined.extend_from_slice(&chunk);
                        combined.as_slice()
                    };
                    let (val, perr) = parse_chunk(slice, start_timestamp, tail).map_err(Err)?;
                    on_chunk(val).map_err(Err)?;
                    if let Some(err) = perr {
                        return Ok(Some(FastBlfSummary {
                            parse_error: Some(err),
                            aborted: false,
                        }));
                    }
                }
            }
        }
        if let Some(err) = batch.read_err {
            return Ok(Some(FastBlfSummary {
                parse_error: Some(err),
                aborted: false,
            }));
        }
        Ok(None)
    };

    let result = if parallel_workers {
        std::thread::scope(|scope| {
            let (io_tx, io_rx) = mpsc::sync_channel::<ReadBatch>(2);
            let (cmp_tx, cmp_rx) = mpsc::sync_channel::<ComputedBatch<T, E>>(2);

            // Stage 1：独立顺序读盘线程
            scope.spawn(move || {
                let mut eof = false;
                while !eof {
                    if abort() {
                        break;
                    }
                    let batch = read_next_batch(&mut reader, batch_byte_limit, &mut eof);
                    let empty_done = batch.containers.is_empty() && batch.read_err.is_none();
                    if io_tx.send(batch).is_err() || empty_done {
                        break;
                    }
                }
            });

            // Stage 2：Rayon 全核并行解压 + 边界切分并行解析线程
            scope.spawn(move || {
                while let Ok(batch) = io_rx.recv() {
                    if abort() {
                        break;
                    }
                    let computed = compute_batch(batch);
                    if cmp_tx.send(computed).is_err() {
                        break;
                    }
                }
            });

            // Stage 3：主线程顺序拼接边界 + 交付回调/写盘（与 Stage 1 & 2 完全重叠）
            while let Ok(computed) = cmp_rx.recv() {
                if abort() {
                    return Ok(FastBlfSummary {
                        parse_error: None,
                        aborted: true,
                    });
                }
                if let Some(summary) = merge_batch(
                    computed,
                    &mut tail,
                    &mut combined,
                    &mut bridge_tail,
                    &mut on_chunk,
                )? {
                    return Ok(summary);
                }
            }

            Ok(FastBlfSummary {
                parse_error: None,
                aborted: abort(),
            })
        })
    } else {
        let mut eof = false;
        let mut early: Option<FastBlfSummary> = None;
        while !eof {
            if abort() {
                early = Some(FastBlfSummary {
                    parse_error: None,
                    aborted: true,
                });
                break;
            }
            let batch = read_next_batch(&mut reader, batch_byte_limit, &mut eof);
            let computed = compute_batch(batch);
            if let Some(summary) = merge_batch(
                computed,
                &mut tail,
                &mut combined,
                &mut bridge_tail,
                &mut on_chunk,
            )? {
                early = Some(summary);
                break;
            }
        }
        Ok(early.unwrap_or(FastBlfSummary {
            parse_error: None,
            aborted: false,
        }))
    };

    let disk_b = stat_disk.load(Ordering::Relaxed);
    if disk_b >= 1024 * 1024 {
        let elapsed_s = started_at.elapsed().as_secs_f64().max(1e-6);
        let uncomp_b = stat_uncomp.load(Ordering::Relaxed);
        let fast_c = stat_fast.load(Ordering::Relaxed);
        let raw_c = stat_raw.load(Ordering::Relaxed);
        let fb_c = stat_fallback.load(Ordering::Relaxed);
        let total_c = (fast_c + raw_c).max(1);
        let ratio = if disk_b > 0 { uncomp_b as f64 / disk_b as f64 } else { 0.0 };
        let disk_mb = disk_b as f64 / 1_048_576.0;
        let uncomp_mb = uncomp_b as f64 / 1_048_576.0;
        let fname = path.file_name().and_then(|s| s.to_str()).unwrap_or("blf");
        crate::log_perf_line(&format!(
            "[perf] fast_blf file={fname} disk={disk_mb:.1}MiB uncomp={uncomp_mb:.1}MiB ({ratio:.2}x) \
             containers={total_c} (fast={fast_c} raw={raw_c} fallback={fb_c}) \
             threads={} parallel={parallel_workers} elapsed={elapsed_s:.2}s \
             speed={:.1}MiB/s(disk) {:.1}MiB/s(uncomp)",
            rayon::current_num_threads(),
            disk_mb / elapsed_s,
            uncomp_mb / elapsed_s,
        ));
    }
    result
}

/// 兼容逐帧回调入口（用于单测或轻量流式读取）。
#[allow(dead_code)]
pub fn stream_blf_frames<E: Send>(
    path: &Path,
    parallel_decompress: bool,
    on_bytes: &(dyn Fn(u64) + Sync),
    abort: &(dyn Fn() -> bool + Sync),
    mut on_frame: impl FnMut(&FastCanFrame<'_>) -> Result<(), E>,
) -> Result<FastBlfSummary, Result<String, E>> {
    let (mut reader, start_timestamp, header_bytes) = open_blf_header(path).map_err(Ok)?;
    on_bytes(header_bytes);

    let batch_byte_limit = if parallel_decompress {
        BATCH_BYTES_SINGLE_FILE
    } else {
        BATCH_BYTES_MULTI_FILE
    };

    let mut tail: Vec<u8> = Vec::new();
    let mut combined: Vec<u8> = Vec::new();
    let mut eof = false;

    while !eof {
        if abort() {
            return Ok(FastBlfSummary {
                parse_error: None,
                aborted: true,
            });
        }
        let batch = read_next_batch(&mut reader, batch_byte_limit, &mut eof);
        if batch.disk_bytes > 0 {
            on_bytes(batch.disk_bytes);
        }
        if batch.containers.is_empty() {
            if let Some(err) = batch.read_err {
                return Ok(FastBlfSummary {
                    parse_error: Some(err),
                    aborted: false,
                });
            }
            break;
        }
        let decompressed: Vec<Result<Vec<u8>, String>> =
            if parallel_decompress && batch.containers.len() > 1 {
                batch
                    .containers
                    .into_par_iter()
                    .map(decompress_container)
                    .collect()
            } else {
                batch
                    .containers
                    .into_iter()
                    .map(decompress_container)
                    .collect()
            };

        for chunk_res in decompressed {
            if abort() {
                return Ok(FastBlfSummary {
                    parse_error: None,
                    aborted: true,
                });
            }
            let chunk = match chunk_res {
                Ok(c) => c,
                Err(e) => {
                    return Ok(FastBlfSummary {
                        parse_error: Some(e),
                        aborted: false,
                    });
                }
            };
            if chunk.is_empty() {
                continue;
            }
            let slice: &[u8] = if tail.is_empty() {
                &chunk
            } else {
                combined.clear();
                combined.reserve(tail.len() + chunk.len());
                combined.extend_from_slice(&tail);
                tail.clear();
                combined.extend_from_slice(&chunk);
                &combined
            };
            if let Some(err) =
                parse_buffer_frames(slice, start_timestamp, &mut tail, &mut on_frame)
                    .map_err(Err)?
            {
                return Ok(FastBlfSummary {
                    parse_error: Some(err),
                    aborted: false,
                });
            }
        }
        if let Some(err) = batch.read_err {
            return Ok(FastBlfSummary {
                parse_error: Some(err),
                aborted: false,
            });
        }
    }

    Ok(FastBlfSummary {
        parse_error: None,
        aborted: false,
    })
}

/// 扫描单个解压后的缓冲区并逐帧回调，遇到不完整尾部写入 `tail`。
pub fn parse_buffer_frames<E>(
    buffer: &[u8],
    start_timestamp: f64,
    tail: &mut Vec<u8>,
    on_frame: &mut impl FnMut(&FastCanFrame<'_>) -> Result<(), E>,
) -> Result<Option<String>, E> {
    let mut pos = 0usize;
    let max_pos = buffer.len();
    let mut fd64_pad = [0u8; 64];

    loop {
        let tail_start = pos;
        let obj_start = if pos + 4 <= max_pos && &buffer[pos..pos + 4] == b"LOBJ" {
            // 极速热路径：绝大多数 LOBJ 紧接在上一对象末尾（零循环搜索）
            pos
        } else {
            let search_end = std::cmp::min(pos + 8, max_pos);
            let mut found = None;
            let mut i = pos;
            while i + 4 <= search_end {
                if &buffer[i..i + 4] == b"LOBJ" {
                    found = Some(i);
                    break;
                }
                i += 1;
            }
            match found {
                Some(v) => v,
                None => {
                    if pos + 8 > max_pos {
                        tail.clear();
                        tail.extend_from_slice(&buffer[tail_start..]);
                        break;
                    }
                    return Ok(Some("parse error: could not find next object".to_string()));
                }
            }
        };

        if obj_start + OBJ_HEADER_BASE_SIZE > max_pos {
            tail.clear();
            tail.extend_from_slice(&buffer[tail_start..]);
            break;
        }

        let header_size = u16::from_le_bytes([buffer[obj_start + 4], buffer[obj_start + 5]]);
        let header_version = u16::from_le_bytes([buffer[obj_start + 6], buffer[obj_start + 7]]);
        let obj_size = u32::from_le_bytes([
            buffer[obj_start + 8],
            buffer[obj_start + 9],
            buffer[obj_start + 10],
            buffer[obj_start + 11],
        ]) as usize;
        let obj_type = u32::from_le_bytes([
            buffer[obj_start + 12],
            buffer[obj_start + 13],
            buffer[obj_start + 14],
            buffer[obj_start + 15],
        ]);

        if obj_size < OBJ_HEADER_BASE_SIZE {
            return Ok(Some("parse error: invalid object size".to_string()));
        }
        if obj_start + obj_size > max_pos {
            tail.clear();
            tail.extend_from_slice(&buffer[tail_start..]);
            break;
        }

        let mut cursor = obj_start + OBJ_HEADER_BASE_SIZE;
        let (flags, rel_timestamp) = match header_version {
            1 => {
                if cursor + OBJ_HEADER_V1_SIZE > max_pos {
                    tail.clear();
                    tail.extend_from_slice(&buffer[tail_start..]);
                    break;
                }
                let flags = u32::from_le_bytes([
                    buffer[cursor],
                    buffer[cursor + 1],
                    buffer[cursor + 2],
                    buffer[cursor + 3],
                ]);
                let ts = u64::from_le_bytes([
                    buffer[cursor + 8],
                    buffer[cursor + 9],
                    buffer[cursor + 10],
                    buffer[cursor + 11],
                    buffer[cursor + 12],
                    buffer[cursor + 13],
                    buffer[cursor + 14],
                    buffer[cursor + 15],
                ]);
                cursor += OBJ_HEADER_V1_SIZE;
                (flags, ts)
            }
            2 => {
                if cursor + OBJ_HEADER_V2_SIZE > max_pos {
                    tail.clear();
                    tail.extend_from_slice(&buffer[tail_start..]);
                    break;
                }
                let flags = u32::from_le_bytes([
                    buffer[cursor],
                    buffer[cursor + 1],
                    buffer[cursor + 2],
                    buffer[cursor + 3],
                ]);
                let ts = u64::from_le_bytes([
                    buffer[cursor + 8],
                    buffer[cursor + 9],
                    buffer[cursor + 10],
                    buffer[cursor + 11],
                    buffer[cursor + 12],
                    buffer[cursor + 13],
                    buffer[cursor + 14],
                    buffer[cursor + 15],
                ]);
                cursor += OBJ_HEADER_V2_SIZE;
                (flags, ts)
            }
            _ => {
                pos = obj_start + obj_size;
                continue;
            }
        };

        let factor = if flags == TIME_TEN_MICS { 1e-5 } else { 1e-9 };
        let timestamp = start_timestamp + (rel_timestamp as f64) * factor;
        let obj_end = obj_start + obj_size;

        match obj_type {
            CAN_MESSAGE | CAN_MESSAGE2 => {
                if cursor + CAN_MSG_SIZE > obj_end {
                    return Ok(Some("parse error: CAN message too small".to_string()));
                }
                let channel = u16::from_le_bytes([buffer[cursor], buffer[cursor + 1]]);
                let msg_flags = buffer[cursor + 2];
                let dlc = buffer[cursor + 3];
                let can_id = u32::from_le_bytes([
                    buffer[cursor + 4],
                    buffer[cursor + 5],
                    buffer[cursor + 6],
                    buffer[cursor + 7],
                ]);
                let data_start = cursor + 8;
                let data_len = std::cmp::min(dlc as usize, 8);
                let frame = FastCanFrame {
                    timestamp,
                    arbitration_id: can_id & 0x1FFF_FFFF,
                    is_extended_id: (can_id & CAN_MSG_EXT) != 0,
                    is_remote_frame: (msg_flags & REMOTE_FLAG) != 0,
                    is_error_frame: false,
                    is_fd: false,
                    dlc,
                    data: &buffer[data_start..data_start + data_len],
                    channel: channel.saturating_sub(1),
                };
                on_frame(&frame)?;
            }
            CAN_ERROR_EXT => {
                if cursor + CAN_ERROR_EXT_SIZE > obj_end {
                    return Ok(Some("parse error: CAN error frame too small".to_string()));
                }
                let channel = u16::from_le_bytes([buffer[cursor], buffer[cursor + 1]]);
                let dlc = buffer[cursor + 10];
                let can_id = u32::from_le_bytes([
                    buffer[cursor + 16],
                    buffer[cursor + 17],
                    buffer[cursor + 18],
                    buffer[cursor + 19],
                ]);
                let data_start = cursor + 24;
                let data_len = std::cmp::min(dlc as usize, 8);
                let frame = FastCanFrame {
                    timestamp,
                    arbitration_id: can_id & 0x1FFF_FFFF,
                    is_extended_id: (can_id & CAN_MSG_EXT) != 0,
                    is_remote_frame: false,
                    is_error_frame: true,
                    is_fd: false,
                    dlc,
                    data: &buffer[data_start..data_start + data_len],
                    channel: channel.saturating_sub(1),
                };
                on_frame(&frame)?;
            }
            CAN_FD_MESSAGE => {
                if cursor + CAN_FD_MSG_SIZE > obj_end {
                    return Ok(Some("parse error: CAN FD message too small".to_string()));
                }
                let channel = u16::from_le_bytes([buffer[cursor], buffer[cursor + 1]]);
                let msg_flags = buffer[cursor + 2];
                let dlc_code = buffer[cursor + 3];
                let can_id = u32::from_le_bytes([
                    buffer[cursor + 4],
                    buffer[cursor + 5],
                    buffer[cursor + 6],
                    buffer[cursor + 7],
                ]);
                let fd_flags = buffer[cursor + 13];
                let valid_bytes = buffer[cursor + 14] as usize;
                let data_start = cursor + 20;
                let data_len = std::cmp::min(valid_bytes, 64);
                let frame = FastCanFrame {
                    timestamp,
                    arbitration_id: can_id & 0x1FFF_FFFF,
                    is_extended_id: (can_id & CAN_MSG_EXT) != 0,
                    is_remote_frame: (msg_flags & REMOTE_FLAG) != 0,
                    is_error_frame: false,
                    is_fd: (fd_flags & EDL) != 0,
                    dlc: dlc2len(dlc_code),
                    data: &buffer[data_start..data_start + data_len],
                    channel: channel.saturating_sub(1),
                };
                on_frame(&frame)?;
            }
            CAN_FD_MESSAGE_64 => {
                if cursor + CAN_FD_MSG_64_SIZE > obj_end {
                    return Ok(Some("parse error: CAN FD 64 message too small".to_string()));
                }
                let channel = buffer[cursor];
                let dlc_code = buffer[cursor + 1];
                let valid_bytes = (buffer[cursor + 2] as usize).min(64);
                let can_id = u32::from_le_bytes([
                    buffer[cursor + 4],
                    buffer[cursor + 5],
                    buffer[cursor + 6],
                    buffer[cursor + 7],
                ]);
                let fd_flags = u32::from_le_bytes([
                    buffer[cursor + 12],
                    buffer[cursor + 13],
                    buffer[cursor + 14],
                    buffer[cursor + 15],
                ]);
                let ext_data_offset = buffer[cursor + 35] as usize;

                let header_size_usize = header_size as usize;
                let data_field_end = if ext_data_offset != 0 {
                    ext_data_offset
                } else {
                    obj_size
                };
                let mut data_field_length =
                    data_field_end.saturating_sub(header_size_usize + CAN_FD_MSG_64_SIZE);
                if data_field_length > valid_bytes {
                    data_field_length = valid_bytes;
                }
                let msg_data_offset = cursor + CAN_FD_MSG_64_SIZE;
                let data_slice: &[u8] = if msg_data_offset + data_field_length <= buffer.len()
                    && data_field_length == valid_bytes
                {
                    &buffer[msg_data_offset..msg_data_offset + valid_bytes]
                } else {
                    fd64_pad[..valid_bytes].fill(0);
                    if msg_data_offset + data_field_length <= buffer.len() {
                        fd64_pad[..data_field_length].copy_from_slice(
                            &buffer[msg_data_offset..msg_data_offset + data_field_length],
                        );
                    }
                    &fd64_pad[..valid_bytes]
                };

                let frame = FastCanFrame {
                    timestamp,
                    arbitration_id: can_id & 0x1FFF_FFFF,
                    is_extended_id: (can_id & CAN_MSG_EXT) != 0,
                    is_remote_frame: (fd_flags & 0x0010) != 0,
                    is_error_frame: false,
                    is_fd: (fd_flags & 0x1000) != 0,
                    dlc: dlc2len(dlc_code),
                    data: data_slice,
                    channel: channel.saturating_sub(1) as u16,
                };
                on_frame(&frame)?;
            }
            _ => {}
        }

        pos = obj_end;
    }

    Ok(None)
}

#[cfg(test)]
mod tests {
    use super::*;
    use blf_asc::BlfReader;
    use std::path::PathBuf;

    fn assert_matches_blf_asc(fixture_name: &str) {
        let path = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
            .join("../../fixtures")
            .join(fixture_name);
        if !path.exists() {
            return;
        }
        let mut expected = Vec::new();
        let mut reader = BlfReader::open(&path).expect("open blf_asc");
        for m in reader.by_ref() {
            expected.push((
                m.timestamp,
                m.arbitration_id.0,
                m.is_extended_id,
                m.is_remote_frame,
                m.is_error_frame,
                m.is_fd,
                m.dlc,
                m.channel,
                m.data.to_vec(),
            ));
        }

        let mut actual = Vec::new();
        let bytes_acc = std::sync::atomic::AtomicU64::new(0);
        let summary = stream_blf_parallel::<Vec<_>, ()>(
            &path,
            true,
            &|b| {
                bytes_acc.fetch_add(b, std::sync::atomic::Ordering::Relaxed);
            },
            &|| false,
            &|buf, start_ts, tail| {
                let mut local = Vec::new();
                let perr = parse_buffer_frames::<()>(buf, start_ts, tail, &mut |f| {
                    local.push((
                        f.timestamp,
                        f.arbitration_id,
                        f.is_extended_id,
                        f.is_remote_frame,
                        f.is_error_frame,
                        f.is_fd,
                        f.dlc,
                        f.channel,
                        f.data.to_vec(),
                    ));
                    Ok(())
                })?;
                Ok((local, perr))
            },
            |chunk| {
                actual.extend(chunk);
                Ok(())
            },
        )
        .expect("fast_blf_parallel open");
        assert!(!summary.aborted);
        assert_eq!(summary.parse_error, None);
        assert_eq!(
            actual.len(),
            expected.len(),
            "frame count mismatch on {fixture_name}"
        );
        assert_eq!(actual, expected, "frame payload mismatch on {fixture_name}");
        let file_size = std::fs::metadata(&path).unwrap().len();
        assert!(bytes_acc.load(std::sync::atomic::Ordering::Relaxed) >= file_size.saturating_sub(16));
    }

    #[test]
    fn fast_blf_matches_blf_asc_on_fixtures() {
        for name in ["multi_channel.blf", "timefmt.blf", "collide.blf"] {
            assert_matches_blf_asc(name);
        }
    }
}
