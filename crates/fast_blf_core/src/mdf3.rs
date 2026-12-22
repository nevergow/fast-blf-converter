//! ASAM MDF 3.x（ETAS INCA `.dat` / `.mdf`）纯 Rust 多核解析引擎。
//!
//! 严格遵循 ASAM MDF 3.00–3.30 规范，支持真实 ETAS INCA 标定录数文件：
//! * `IDBLOCK`（64 B）：魔数 `"MDF     "`、默认字节序（Intel/Motorola）、版本号、代码页；
//! * `HDBLOCK`：采集启动日期/时间（`DD:MM:YYYY` + `HH:MM:SS`）及 MDF 3.20+ `start_timestamp`
//!   （UTC 纳秒）+ `utc_time_offset`；缺失/无效时自动回退到文件系统属性时间（created/modified）；
//! * `DGBLOCK` / `CGBLOCK`：支持已排序（`num_record_ids == 0`）与未排序（`num_record_ids = 1/2`）
//!   数据块，块指针环检测防畸形文件死循环；
//! * `CNBLOCK`：支持 `long_name` / `short_name` / `display_name`、全量数值数据类型
//!   （无符号/有符号整型、IEEE 754 float/double、Intel/Motorola 显式与默认字节序）、
//!   任意位偏移 + `additional_byte_offset`（支持 >8 KiB 宽记录）及无显式时间通道时按采样率合成时间；
//! * `CCBLOCK`：支持 1:1、线性（`p1 + p2*x`）、查表插值/非插值、多项式、指数、对数、
//!   ASAM-MCD2 有理函数（`RAT_FUNC`）、简单文本公式与文本枚举表（保留数值）；
//! * 文本编码：自动兼容 UTF-8 / GB18030 / Windows-1252（复用孤立高位字节判别避免 `°C` 乱码）。

use std::collections::{BTreeMap, HashMap, HashSet};
use std::fs::File;
use std::io::{Read, Seek, SeekFrom};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};

use chrono::{DateTime, Datelike, Local, Timelike, Utc};
use encoding_rs::{GB18030, WINDOWS_1252};

use crate::decoder::{FileTiming, MessagePlan, SignalPlan, WallClock};
use crate::error::CoreError;
use crate::{ByteOrder, bit_slice::SignalValueType};

/// INCA / MDF 数据在统一通道树中的专属虚拟通道号（避开 CAN 1..=64）。
pub const MDF_VIRTUAL_CHANNEL: u32 = 100;

/// MDF 通道组在 `MessagePlan` 中分配的虚拟 frame_id 起始偏移（高位标记防与 CAN ID 冲突）。
pub const MDF_FRAME_ID_BASE: u32 = 0x4000_0000;

/// 流式读取 `DT` 数据块的单块缓冲大小（4 MiB）。
const DT_CHUNK_BYTES: usize = 4 * 1024 * 1024;

/// 字节序。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Endian {
    Little,
    Big,
}

/// `.dat` 启动时间来源，供界面 tooltip 与日志透明展示。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum StartTimeSource {
    /// MDF 3.20+ `HDBLOCK.start_timestamp`（含毫秒精度）。
    HdTimestamp,
    /// MDF `HDBLOCK` `date` + `time` 字段。
    HdDateTime,
    /// `HDBLOCK` 时间缺失或无效，回退至文件系统属性时间（创建时间/修改时间）。
    FileMetadata,
}

impl StartTimeSource {
    pub fn label_zh(self) -> &'static str {
        match self {
            Self::HdTimestamp => "MDF 文件头启动时间戳 (HDBLOCK)",
            Self::HdDateTime => "MDF 文件头启动日期时间 (HDBLOCK)",
            Self::FileMetadata => "文件属性时间 (回退)",
        }
    }
}

/// 通道数值原始类型（已结合 `IDBLOCK.default_byte_order` 解析完最终字节序）。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum MdfDataType {
    Unsigned(Endian),
    Signed(Endian),
    Float32(Endian),
    Float64(Endian),
}

/// `CCBLOCK` 物理换算公式。
#[derive(Debug, Clone)]
pub enum MdfConversion {
    Identity,
    Linear {
        offset: f64,
        factor: f64,
    },
    /// `(raw, phys)` 递增查表；`interpolate=true` 为类型 1，`false` 为类型 2。
    Tabular {
        pairs: Vec<(f64, f64)>,
        interpolate: bool,
    },
    /// 类型 6：`(p2 - p4 * (x - p5 - p6)) / (p3 * (x - p5 - p6) - p1)`。
    Polynomial([f64; 6]),
    /// 类型 7：指数转换。
    Exponential([f64; 7]),
    /// 类型 8：对数转换。
    Logarithmic([f64; 7]),
    /// 类型 9：ASAM-MCD2 `RAT_FUNC` `(p1*x^2 + p2*x + p3) / (p4*x^2 + p5*x + p6)`。
    Rational([f64; 6]),
    /// MDF 4.x 类型 6：区间查表 `(key_min, key_max, val)` + 默认值。
    RangeTabular {
        ranges: Vec<(f64, f64, f64)>,
        default: f64,
    },
}

impl MdfConversion {
    #[inline]
    pub fn apply(&self, raw: f64) -> f64 {
        match self {
            Self::Identity => raw,
            Self::Linear { offset, factor } => raw * *factor + *offset,
            Self::Tabular { pairs, interpolate } => {
                if pairs.is_empty() {
                    return raw;
                }
                if pairs.len() == 1 {
                    return pairs[0].1;
                }
                if raw <= pairs[0].0 {
                    return pairs[0].1;
                }
                let last = pairs.len() - 1;
                if raw >= pairs[last].0 {
                    return pairs[last].1;
                }
                // 二分定位 raw 所在区间 [lo, hi]
                let idx = pairs.partition_point(|&(x, _)| x < raw);
                if idx == 0 {
                    return pairs[0].1;
                }
                let (x0, y0) = pairs[idx - 1];
                let (x1, y1) = pairs[idx];
                if (x1 - raw).abs() == 0.0 {
                    return y1;
                }
                if *interpolate && (x1 - x0).abs() > 0.0 {
                    let frac = (raw - x0) / (x1 - x0);
                    y0 + frac * (y1 - y0)
                } else {
                    y0
                }
            }
            Self::Polynomial(p) => {
                let d = raw - p[4] - p[5];
                let denom = p[2] * d - p[0];
                if denom.abs() < 1e-30 {
                    f64::NAN
                } else {
                    (p[1] - p[3] * d) / denom
                }
            }
            Self::Exponential(p) => {
                let d = raw - p[6];
                if p[3] == 0.0 {
                    if p[0] == 0.0 || p[1] == 0.0 {
                        return f64::NAN;
                    }
                    let inner = (d * p[5] - p[2]) / p[0];
                    if inner > 0.0 {
                        inner.ln() / p[1]
                    } else {
                        f64::NAN
                    }
                } else {
                    if p[3] == 0.0 || p[4] == 0.0 || d == 0.0 {
                        return f64::NAN;
                    }
                    let inner = (p[2] / d - p[5]) / p[3];
                    if inner > 0.0 {
                        inner.ln() / p[4]
                    } else {
                        f64::NAN
                    }
                }
            }
            Self::Logarithmic(p) => {
                let d = raw - p[6];
                if p[3] == 0.0 {
                    if p[0] == 0.0 || p[1] == 0.0 {
                        return f64::NAN;
                    }
                    (((d * p[5] - p[2]) / p[0]).exp()) / p[1]
                } else {
                    if p[3] == 0.0 || p[4] == 0.0 || d == 0.0 {
                        return f64::NAN;
                    }
                    (((p[2] / d - p[5]) / p[3]).exp()) / p[4]
                }
            }
            Self::Rational(p) => {
                let x2 = raw * raw;
                let num = p[0] * x2 + p[1] * raw + p[2];
                let den = p[3] * x2 + p[4] * raw + p[5];
                if den.abs() < 1e-30 {
                    f64::NAN
                } else {
                    num / den
                }
            }
            Self::RangeTabular { ranges, default } => {
                for &(lo, hi, val) in ranges {
                    if raw >= lo && raw <= hi {
                        return val;
                    }
                }
                *default
            }
        }
    }

    pub fn linear_factor_offset(&self) -> (f64, f64) {
        match self {
            Self::Linear { offset, factor } => (*factor, *offset),
            _ => (1.0, 0.0),
        }
    }
}

/// MDF 4.x 数据分块描述符（兼容 `##DT` 原始块与 `##DZ` 压缩块）。
#[derive(Debug, Clone)]
pub enum MdfDataChunk {
    Raw {
        offset: u64,
        len: u64,
    },
    Deflate {
        offset: u64,
        comp_len: u64,
        org_len: u64,
        zip_type: u8,
        zip_param: u32,
    },
}

/// 单个通道（`CNBLOCK` / `##CN`）描述。
#[derive(Debug, Clone)]
pub struct MdfChannel {
    pub name: String,
    pub unit: String,
    pub description: String,
    pub is_time: bool,
    /// 记录内总位偏移：`additional_byte_offset * 8 + start_bit_offset`。
    pub bit_offset: usize,
    pub num_bits: u16,
    pub data_type: MdfDataType,
    pub conversion: MdfConversion,
    pub min: Option<f64>,
    pub max: Option<f64>,
    pub sampling_rate_s: Option<f64>,
    /// MDF 4.x 虚拟主/数据通道（`cn_type == 3 || 6`）：物理值由 `conversion.apply(rec_idx)` 合成。
    pub is_virtual_master: bool,
    /// MDF 4.x 失效位索引（位于每条记录末尾 `inval_bytes` 区）。
    pub inval_bit_pos: Option<u32>,
    /// MDF 4.x 全无效标志（`cn_flags & 0x01 != 0`）。
    pub all_invalid: bool,
    /// 值到文本枚举映射（MDF 4.x `##CC` type 7 等）。
    pub enum_values: BTreeMap<i64, String>,
}

/// 单个通道组（`CGBLOCK` / `##CG`）描述。
#[derive(Debug, Clone)]
pub struct MdfChannelGroup {
    pub dg_index: usize,
    pub cg_index: usize,
    pub group_name: String,
    pub data_offset: u64,
    pub num_record_ids: u16,
    pub record_id: u16,
    pub record_size: usize,
    pub num_records: u64,
    pub time_channel: Option<MdfChannel>,
    pub channels: Vec<MdfChannel>,
    /// 估算或声明的采样周期（毫秒）。
    pub cycle_ms: Option<f64>,
    /// MDF 4.x 记录 ID 字节数（0/1/2/4/8；MDF 3.x 未排序时为 1）。
    pub rec_id_size: u8,
    /// MDF 4.x 每条记录末尾的失效字节数（`cg_inval_bytes`）。
    pub inval_bytes: usize,
    /// MDF 4.x 64 位记录 ID。
    pub record_id_u64: u64,
    /// MDF 4.x 数据分块序列（`##DT`/`##DZ`/`##DL`/`##HL`）；MDF 3.x 为空并走 `data_offset`。
    pub data_chunks: Vec<MdfDataChunk>,
}

/// 已解析元数据的 MDF 3.x 文件句柄。
#[derive(Debug, Clone)]
pub struct Mdf3File {
    pub path: PathBuf,
    pub file_size: u64,
    pub version_num: u16,
    pub program_id: String,
    pub default_endian: Endian,
    pub code_page: u16,
    pub start_wall: Option<WallClock>,
    pub start_epoch: f64,
    pub start_source: StartTimeSource,
    pub groups: Vec<MdfChannelGroup>,
}

/// 快速判断路径是否为 MDF 3.x / 4.x（`.dat` / `.mdf` / `.mf4`）文件。
///
/// 先检查扩展名或魔数 `"MDF     "` / `"UnFinMF "`，避免误判 BLF 文件。
pub fn is_mdf3_path(path: &Path) -> bool {
    let ext_match = path
        .extension()
        .and_then(|e| e.to_str())
        .map(|e| {
            let low = e.to_ascii_lowercase();
            low == "dat" || low == "mdf" || low == "mf4"
        })
        .unwrap_or(false);
    if ext_match {
        return true;
    }
    has_mdf3_magic(path)
}

/// 仅通过前 8 字节魔数检查文件头是否为 `"MDF     "` 或 `"UnFinMF "`。
pub fn has_mdf3_magic(path: &Path) -> bool {
    let Ok(mut f) = File::open(path) else {
        return false;
    };
    let mut magic = [0u8; 8];
    f.read_exact(&mut magic).is_ok() && (&magic == b"MDF     " || &magic == b"UnFinMF ")
}

/// 仅读取 MDF 3.x 文件的启动时间基准（供 `read_file_timing` 复用）。
pub fn read_mdf3_timing(path: &Path) -> FileTiming {
    match Mdf3File::read_header_only(path) {
        Ok((wall, epoch, _source)) => FileTiming {
            path: path.to_path_buf(),
            wall,
            header_epoch: epoch,
        },
        Err(_) => {
            let (wall, epoch) = fallback_file_metadata_time(path);
            FileTiming {
                path: path.to_path_buf(),
                wall,
                header_epoch: epoch,
            }
        }
    }
}

#[inline]
fn read_u16(bytes: &[u8], off: usize, endian: Endian) -> u16 {
    let arr = [bytes[off], bytes[off + 1]];
    match endian {
        Endian::Little => u16::from_le_bytes(arr),
        Endian::Big => u16::from_be_bytes(arr),
    }
}

#[inline]
fn read_i16(bytes: &[u8], off: usize, endian: Endian) -> i16 {
    let arr = [bytes[off], bytes[off + 1]];
    match endian {
        Endian::Little => i16::from_le_bytes(arr),
        Endian::Big => i16::from_be_bytes(arr),
    }
}

#[inline]
fn read_u32(bytes: &[u8], off: usize, endian: Endian) -> u32 {
    let arr = [bytes[off], bytes[off + 1], bytes[off + 2], bytes[off + 3]];
    match endian {
        Endian::Little => u32::from_le_bytes(arr),
        Endian::Big => u32::from_be_bytes(arr),
    }
}

#[inline]
fn read_u64(bytes: &[u8], off: usize, endian: Endian) -> u64 {
    let arr = [
        bytes[off],
        bytes[off + 1],
        bytes[off + 2],
        bytes[off + 3],
        bytes[off + 4],
        bytes[off + 5],
        bytes[off + 6],
        bytes[off + 7],
    ];
    match endian {
        Endian::Little => u64::from_le_bytes(arr),
        Endian::Big => u64::from_be_bytes(arr),
    }
}

#[inline]
fn read_f64(bytes: &[u8], off: usize, endian: Endian) -> f64 {
    f64::from_bits(read_u64(bytes, off, endian))
}

/// 解码 MDF 3.x 定长/TXBLOCK 文本：截断 `\0` 后优先 UTF-8，否则按 code_page 或高位字节连续性选 GB18030 / Windows-1252。
fn decode_mdf_text(raw: &[u8], code_page: u16) -> String {
    let nul_end = raw.iter().position(|&b| b == 0).unwrap_or(raw.len());
    let slice = &raw[..nul_end];
    if slice.is_empty() {
        return String::new();
    }
    if let Ok(s) = std::str::from_utf8(slice) {
        return s.trim().to_string();
    }
    if code_page == 936 || code_page == 54936 {
        let (cow, _, _) = GB18030.decode(slice);
        return cow.trim().to_string();
    }
    // 检查连续高位字节最大游程：孤立高位字节（如 0xB0 'C' -> °C）走 Windows-1252，成串高位字节走 GB18030。
    let mut max_run = 0usize;
    let mut run = 0usize;
    for &b in slice {
        if b >= 0x80 {
            run += 1;
            max_run = max_run.max(run);
        } else {
            run = 0;
        }
    }
    if max_run >= 2 {
        let (cow, _, _) = GB18030.decode(slice);
        cow.trim().to_string()
    } else {
        let (cow, _, _) = WINDOWS_1252.decode(slice);
        cow.trim().to_string()
    }
}

/// 解析 MDF `HDBLOCK` 日期与时间字符串（标准为 `DD:MM:YYYY` + `HH:MM:SS`，兼容常见变体）。
fn parse_hd_date_time(date_str: &str, time_str: &str) -> Option<WallClock> {
    let date_parts: Vec<u16> = date_str
        .split(|c: char| c == ':' || c == '-' || c == '/' || c == '.')
        .filter(|s| !s.is_empty())
        .filter_map(|s| s.trim().parse::<u16>().ok())
        .collect();
    let time_parts: Vec<u16> = time_str
        .split(|c: char| c == ':' || c == '.')
        .filter(|s| !s.is_empty())
        .filter_map(|s| s.trim().parse::<u16>().ok())
        .collect();
    if date_parts.len() < 3 || time_parts.len() < 3 {
        return None;
    }
    let (year, month, day) = if date_parts[0] >= 1900 {
        (date_parts[0], date_parts[1], date_parts[2])
    } else {
        (date_parts[2], date_parts[1], date_parts[0])
    };
    if year < 1990 || year > 2100 {
        return None;
    }
    let millis = time_parts.get(3).copied().unwrap_or(0).min(999);
    let wc = WallClock {
        year,
        month,
        day,
        hour: time_parts[0],
        minute: time_parts[1],
        second: time_parts[2],
        millis,
    };
    if wc.is_valid() && wc.epoch_seconds().is_some() {
        Some(wc)
    } else {
        None
    }
}

/// 从文件属性（创建时间优先，失败时取修改时间）计算本地墙钟时间作为回退。
pub(crate) fn fallback_file_metadata_time(path: &Path) -> (Option<WallClock>, f64) {
    let Ok(meta) = std::fs::metadata(path) else {
        return (None, 0.0);
    };
    let sys_time = meta.created().or_else(|_| meta.modified()).ok();
    let Some(st) = sys_time else {
        return (None, 0.0);
    };
    let local_dt: DateTime<Local> = DateTime::from(st);
    let wc = WallClock {
        year: local_dt.year().max(1970) as u16,
        month: local_dt.month() as u16,
        day: local_dt.day() as u16,
        hour: local_dt.hour() as u16,
        minute: local_dt.minute() as u16,
        second: local_dt.second() as u16,
        millis: (local_dt.nanosecond() / 1_000_000).min(999) as u16,
    };
    if wc.is_valid() {
        let ep = wc.epoch_seconds().unwrap_or(0.0);
        (Some(wc), ep)
    } else {
        (None, 0.0)
    }
}

/// 根据 `HDBLOCK` 字段和文件属性决定最终的启动墙钟时间（精确匹配 INCA 文件属性中的启动时间）。
fn resolve_start_time(
    path: &Path,
    date_str: &str,
    time_str: &str,
    start_ts_ns: Option<u64>,
    utc_offset_hours: Option<i16>,
) -> (Option<WallClock>, f64, StartTimeSource) {
    let hd_dt = parse_hd_date_time(date_str, time_str);

    // MDF 3.20+ `start_timestamp`（纳秒 UTC）
    if let Some(ns) = start_ts_ns.filter(|&v| v > 631_152_000_000_000_000) {
        // > 1990-01-01 UTC
        let secs = (ns / 1_000_000_000) as i64;
        let sub_ms = ((ns % 1_000_000_000) / 1_000_000) as u16;
        let offset_secs = match utc_offset_hours {
            Some(h) if (-12..=14).contains(&h) => (h as i64) * 3600,
            _ => Local::now().offset().local_minus_utc() as i64,
        };
        if let Some(local_naive) = DateTime::<Utc>::from_timestamp(secs + offset_secs, 0) {
            let mut candidate = WallClock {
                year: local_naive.year() as u16,
                month: local_naive.month() as u16,
                day: local_naive.day() as u16,
                hour: local_naive.hour() as u16,
                minute: local_naive.minute() as u16,
                second: local_naive.second() as u16,
                millis: sub_ms.min(999),
            };
            // 若 HDBLOCK 同时给了有效的 date+time，但工具未填 utc_time_offset_hours（留 0），
            // 以 date+time 的本地日期时刻为准并保留 start_timestamp 的毫秒小数部分。
            if let Some(ref dt_wc) = hd_dt {
                if let (Some(c_ep), Some(d_ep)) = (candidate.epoch_seconds(), dt_wc.epoch_seconds()) {
                    let diff = (c_ep - d_ep).abs();
                    if diff > 10.0 && diff <= 15.0 * 3600.0 {
                        candidate = WallClock {
                            millis: sub_ms.min(999),
                            ..dt_wc.clone()
                        };
                    }
                }
            }
            if candidate.is_valid() {
                if let Some(ep) = candidate.epoch_seconds() {
                    return (Some(candidate), ep, StartTimeSource::HdTimestamp);
                }
            }
        }
    }

    if let Some(wc) = hd_dt {
        let ep = wc.epoch_seconds().unwrap_or(0.0);
        return (Some(wc), ep, StartTimeSource::HdDateTime);
    }

    let (wc, ep) = fallback_file_metadata_time(path);
    (wc, ep, StartTimeSource::FileMetadata)
}

fn read_block_endian(
    file: &mut File,
    offset: u64,
    file_size: u64,
    endian: Endian,
) -> Result<([u8; 2], Vec<u8>), CoreError> {
    if offset == 0 || offset + 4 > file_size {
        return Err(CoreError::blf_parse(format!(
            "MDF 块偏移越界：offset={offset}, file_size={file_size}"
        )));
    }
    file.seek(SeekFrom::Start(offset))
        .map_err(|e| CoreError::blf_open(format!("MDF 定位失败：{e}")))?;
    let mut hdr = [0u8; 4];
    file.read_exact(&mut hdr)
        .map_err(|e| CoreError::blf_parse(format!("MDF 块头读取失败：{e}")))?;
    let size = read_u16(&hdr, 2, endian) as usize;
    if size < 4 || offset + size as u64 > file_size {
        return Err(CoreError::blf_parse(format!(
            "MDF 块大小非法：tag={:?} size={size} offset={offset} file_size={file_size}",
            String::from_utf8_lossy(&hdr[0..2])
        )));
    }
    let mut buf = vec![0u8; size];
    buf[0..4].copy_from_slice(&hdr);
    if size > 4 {
        file.read_exact(&mut buf[4..])
            .map_err(|e| CoreError::blf_parse(format!("MDF 块体读取失败：{e}")))?;
    }
    Ok(([hdr[0], hdr[1]], buf))
}

fn read_tx_block(
    file: &mut File,
    offset: u32,
    file_size: u64,
    endian: Endian,
    code_page: u16,
) -> Option<String> {
    if offset == 0 || (offset as u64) + 4 > file_size {
        return None;
    }
    let (tag, buf) = read_block_endian(file, offset as u64, file_size, endian).ok()?;
    if &tag != b"TX" || buf.len() <= 4 {
        return None;
    }
    let text = decode_mdf_text(&buf[4..], code_page);
    if text.is_empty() {
        None
    } else {
        Some(text)
    }
}

fn read_ce_name(
    file: &mut File,
    offset: u32,
    file_size: u64,
    endian: Endian,
    code_page: u16,
) -> Option<String> {
    if offset == 0 || (offset as u64) + 6 > file_size {
        return None;
    }
    let (tag, buf) = read_block_endian(file, offset as u64, file_size, endian).ok()?;
    if &tag != b"CE" || buf.len() < 12 {
        return None;
    }
    let ext_type = read_u16(&buf, 4, endian);
    match ext_type {
        // 2 = DIM（INCA 常用：description 12..92, ecu_id 92..124）
        2 => {
            if buf.len() >= 92 {
                let desc = decode_mdf_text(&buf[12..92], code_page);
                if !desc.is_empty() {
                    return Some(desc);
                }
            }
            if buf.len() >= 124 {
                let ecu = decode_mdf_text(&buf[92..124], code_page);
                if !ecu.is_empty() {
                    return Some(ecu);
                }
            }
            None
        }
        // 19 = Vector CAN / INCA source（msg_name 14..50, sender 50..86）
        19 => {
            if buf.len() >= 50 {
                let msg = decode_mdf_text(&buf[14..50], code_page);
                if !msg.is_empty() {
                    return Some(msg);
                }
            }
            None
        }
        _ => None,
    }
}

fn read_cc_block(
    file: &mut File,
    offset: u32,
    file_size: u64,
    endian: Endian,
    code_page: u16,
) -> (String, Option<f64>, Option<f64>, MdfConversion) {
    if offset == 0 || (offset as u64) + 46 > file_size {
        return (String::new(), None, None, MdfConversion::Identity);
    }
    let Ok((tag, buf)) = read_block_endian(file, offset as u64, file_size, endian) else {
        return (String::new(), None, None, MdfConversion::Identity);
    };
    if &tag != b"CC" || buf.len() < 46 {
        return (String::new(), None, None, MdfConversion::Identity);
    }
    let range_valid = read_u16(&buf, 4, endian) != 0;
    let phys_min = if range_valid {
        let v = read_f64(&buf, 6, endian);
        v.is_finite().then_some(v)
    } else {
        None
    };
    let phys_max = if range_valid {
        let v = read_f64(&buf, 14, endian);
        v.is_finite().then_some(v)
    } else {
        None
    };
    let unit = decode_mdf_text(&buf[22..42], code_page);
    let conv_type = read_u16(&buf, 42, endian);
    let size_info = read_u16(&buf, 44, endian) as usize;
    let params = &buf[46..];

    let conv = match conv_type {
        65535 => MdfConversion::Identity,
        0 if params.len() >= 16 => {
            let p1 = read_f64(params, 0, endian);
            let p2 = read_f64(params, 8, endian);
            if p1.is_finite() && p2.is_finite() {
                MdfConversion::Linear {
                    offset: p1,
                    factor: p2,
                }
            } else {
                MdfConversion::Identity
            }
        }
        1 | 2 => {
            let n = size_info.min(params.len() / 16);
            let mut pairs = Vec::with_capacity(n);
            for i in 0..n {
                let x = read_f64(params, i * 16, endian);
                let y = read_f64(params, i * 16 + 8, endian);
                if x.is_finite() && y.is_finite() {
                    pairs.push((x, y));
                }
            }
            pairs.sort_by(|a, b| a.0.total_cmp(&b.0));
            MdfConversion::Tabular {
                pairs,
                interpolate: conv_type == 1,
            }
        }
        6 if params.len() >= 48 => {
            let mut p = [0.0; 6];
            for i in 0..6 {
                p[i] = read_f64(params, i * 8, endian);
            }
            MdfConversion::Polynomial(p)
        }
        7 if params.len() >= 56 => {
            let mut p = [0.0; 7];
            for i in 0..7 {
                p[i] = read_f64(params, i * 8, endian);
            }
            MdfConversion::Exponential(p)
        }
        8 if params.len() >= 56 => {
            let mut p = [0.0; 7];
            for i in 0..7 {
                p[i] = read_f64(params, i * 8, endian);
            }
            MdfConversion::Logarithmic(p)
        }
        9 if params.len() >= 48 => {
            let mut p = [0.0; 6];
            for i in 0..6 {
                p[i] = read_f64(params, i * 8, endian);
            }
            MdfConversion::Rational(p)
        }
        // 11 / 12 Verbal / Range-to-Text 等保留数值原样，确保离散枚举信号能正常画图和导出
        _ => MdfConversion::Identity,
    };
    (unit, phys_min, phys_max, conv)
}

fn map_signal_data_type(raw_type: u16, default_endian: Endian) -> Option<MdfDataType> {
    match raw_type {
        0 => Some(MdfDataType::Unsigned(default_endian)),
        1 => Some(MdfDataType::Signed(default_endian)),
        2 => Some(MdfDataType::Float32(default_endian)),
        3 => Some(MdfDataType::Float64(default_endian)),
        9 => Some(MdfDataType::Unsigned(Endian::Big)),
        10 => Some(MdfDataType::Signed(Endian::Big)),
        11 => Some(MdfDataType::Float32(Endian::Big)),
        12 => Some(MdfDataType::Float64(Endian::Big)),
        13 => Some(MdfDataType::Unsigned(Endian::Little)),
        14 => Some(MdfDataType::Signed(Endian::Little)),
        15 => Some(MdfDataType::Float32(Endian::Little)),
        16 => Some(MdfDataType::Float64(Endian::Little)),
        // 7 = String, 8 = ByteArray 等非数值通道跳过
        _ => None,
    }
}

/// 从单条 MDF 记录字节切片中按通道定义解码出物理 `f64` 值。
#[inline]
pub fn decode_mdf_channel(record: &[u8], ch: &MdfChannel) -> Option<f64> {
    let bit_off = ch.bit_offset;
    let nbits = ch.num_bits as usize;
    if nbits == 0 || nbits > 64 {
        return None;
    }
    let end_byte = (bit_off + nbits + 7) / 8;
    if end_byte > record.len() {
        return None;
    }

    let raw_f64: f64 = match ch.data_type {
        MdfDataType::Float32(endian) if bit_off % 8 == 0 && nbits == 32 => {
            let b = bit_off / 8;
            let arr = [record[b], record[b + 1], record[b + 2], record[b + 3]];
            let v = match endian {
                Endian::Little => f32::from_le_bytes(arr),
                Endian::Big => f32::from_be_bytes(arr),
            };
            v as f64
        }
        MdfDataType::Float64(endian) if bit_off % 8 == 0 && nbits == 64 => {
            let b = bit_off / 8;
            read_f64(record, b, endian)
        }
        MdfDataType::Unsigned(endian) if bit_off % 8 == 0 && matches!(nbits, 8 | 16 | 32 | 64) => {
            let b = bit_off / 8;
            match nbits {
                8 => record[b] as f64,
                16 => read_u16(record, b, endian) as f64,
                32 => read_u32(record, b, endian) as f64,
                64 => read_u64(record, b, endian) as f64,
                _ => unreachable!(),
            }
        }
        MdfDataType::Signed(endian) if bit_off % 8 == 0 && matches!(nbits, 8 | 16 | 32 | 64) => {
            let b = bit_off / 8;
            match nbits {
                8 => (record[b] as i8) as f64,
                16 => read_i16(record, b, endian) as f64,
                32 => (read_u32(record, b, endian) as i32) as f64,
                64 => (read_u64(record, b, endian) as i64) as f64,
                _ => unreachable!(),
            }
        }
        MdfDataType::Unsigned(endian) => extract_bits_mdf(record, bit_off, nbits, endian) as f64,
        MdfDataType::Signed(endian) => {
            let raw = extract_bits_mdf(record, bit_off, nbits, endian);
            let signed = if nbits == 64 {
                raw as i64
            } else {
                let shift = 64 - nbits;
                ((raw << shift) as i64) >> shift
            };
            signed as f64
        }
        MdfDataType::Float32(endian) => {
            let raw = extract_bits_mdf(record, bit_off, nbits.min(32), endian) as u32;
            f32::from_bits(raw) as f64
        }
        MdfDataType::Float64(endian) => {
            let raw = extract_bits_mdf(record, bit_off, nbits.min(64), endian);
            f64::from_bits(raw)
        }
    };

    if !raw_f64.is_finite() {
        return None;
    }
    let phys = ch.conversion.apply(raw_f64);
    phys.is_finite().then_some(phys)
}

#[inline]
fn extract_bits_mdf(record: &[u8], bit_off: usize, nbits: usize, endian: Endian) -> u64 {
    let mut out = 0u64;
    match endian {
        Endian::Little => {
            for i in 0..nbits {
                let pos = bit_off + i;
                let bit = (record[pos / 8] >> (pos % 8)) & 1;
                out |= (bit as u64) << i;
            }
        }
        Endian::Big => {
            for i in 0..nbits {
                let pos = bit_off + i;
                let bit = (record[pos / 8] >> (7 - (pos % 8))) & 1;
                out = (out << 1) | (bit as u64);
            }
        }
    }
    out
}

/// 清理通道组名，去掉 INCA 多行冗余注释只保留首行简短标识。
fn clean_group_name(raw: &str, fallback_idx: usize) -> String {
    for line in raw.lines() {
        let trimmed = line.trim();
        if trimmed.is_empty() {
            continue;
        }
        // 跳过纯分隔线或空标记
        if trimmed.chars().all(|c| c == '-' || c == '=' || c == '*') {
            continue;
        }
        let cleaned: String = trimmed
            .chars()
            .take(48)
            .map(|c| match c {
                '/' | '\\' | ':' | '*' | '?' | '"' | '<' | '>' | '|' => '_',
                _ => c,
            })
            .collect();
        let cleaned = cleaned.trim().to_string();
        if !cleaned.is_empty() {
            return cleaned;
        }
    }
    format!("Group_{}", fallback_idx + 1)
}

impl Mdf3File {
    /// 轻量读取 `IDBLOCK + HDBLOCK` 启动时间，不遍历后续块（自动兼容 MDF 3.x / 4.x）。
    pub fn read_header_only(path: &Path) -> Result<(Option<WallClock>, f64, StartTimeSource), CoreError> {
        let mut file = File::open(path)
            .map_err(|e| CoreError::blf_open(format!("无法打开 DAT/MDF 文件 {}：{e}", path.display())))?;
        let file_size = file
            .metadata()
            .map_err(|e| CoreError::blf_open(format!("无法读取文件元数据：{e}")))?
            .len();
        if file_size < 104 {
            return Err(CoreError::blf_parse(format!(
                "DAT/MDF 文件过小（{file_size} 字节）：{}",
                path.display()
            )));
        }
        let mut id_buf = [0u8; 64];
        file.read_exact(&mut id_buf)
            .map_err(|e| CoreError::blf_parse(format!("读取 MDF IDBLOCK 失败：{e}")))?;
        if crate::mdf4::is_mdf4_header(&id_buf) {
            return crate::mdf4::read_mdf4_header_only(path);
        }
        if file_size < 128 {
            return Err(CoreError::blf_parse(format!(
                "DAT/MDF 文件过小（{file_size} 字节）：{}",
                path.display()
            )));
        }
        if &id_buf[0..8] != b"MDF     " {
            return Err(CoreError::blf_parse(format!(
                "文件头不是标准 ASAM MDF 3.x/4.x（期望 \"MDF     \"）：{}",
                path.display()
            )));
        }
        let endian = if id_buf[24] == 0 && id_buf[25] == 0 {
            Endian::Little
        } else {
            Endian::Big
        };
        let code_page = read_u16(&id_buf, 30, endian);
        let (hd_tag, hd_buf) = read_block_endian(&mut file, 64, file_size, endian)?;
        if &hd_tag != b"HD" || hd_buf.len() < 36 {
            return Err(CoreError::blf_parse("MDF HDBLOCK 头标识无效".to_string()));
        }
        let date_str = decode_mdf_text(&hd_buf[18..28], code_page);
        let time_str = decode_mdf_text(&hd_buf[28..36], code_page);
        let start_ts_ns = if hd_buf.len() >= 172 {
            Some(read_u64(&hd_buf, 164, endian))
        } else {
            None
        };
        let utc_offset = if hd_buf.len() >= 174 {
            Some(read_i16(&hd_buf, 172, endian))
        } else {
            None
        };
        Ok(resolve_start_time(
            path,
            &date_str,
            &time_str,
            start_ts_ns,
            utc_offset,
        ))
    }

    /// 打开并解析 MDF 3.x / 4.x 全部元数据块（不读取采样数据体，大文件毫秒级返回）。
    pub fn open(path: &Path) -> Result<Self, CoreError> {
        let mut file = File::open(path)
            .map_err(|e| CoreError::blf_open(format!("无法打开 DAT/MDF 文件 {}：{e}", path.display())))?;
        let file_size = file
            .metadata()
            .map_err(|e| CoreError::blf_open(format!("无法读取文件元数据：{e}")))?
            .len();
        if file_size < 104 {
            return Err(CoreError::blf_parse(format!(
                "DAT/MDF 文件过小（{file_size} 字节）：{}",
                path.display()
            )));
        }
        let mut id_buf = [0u8; 64];
        file.read_exact(&mut id_buf)
            .map_err(|e| CoreError::blf_parse(format!("读取 MDF IDBLOCK 失败：{e}")))?;
        if crate::mdf4::is_mdf4_header(&id_buf) {
            return crate::mdf4::open_mdf4(path);
        }
        if file_size < 128 {
            return Err(CoreError::blf_parse(format!(
                "DAT/MDF 文件过小（{file_size} 字节）：{}",
                path.display()
            )));
        }
        if &id_buf[0..8] != b"MDF     " {
            return Err(CoreError::blf_parse(format!(
                "文件头不是标准 ASAM MDF 3.x/4.x（期望 \"MDF     \"）：{}",
                path.display()
            )));
        }
        let default_endian = if id_buf[24] == 0 && id_buf[25] == 0 {
            Endian::Little
        } else {
            Endian::Big
        };
        let version_num = read_u16(&id_buf, 28, default_endian);
        let code_page = read_u16(&id_buf, 30, default_endian);
        let program_id = decode_mdf_text(&id_buf[16..24], code_page);

        let (hd_tag, hd_buf) = read_block_endian(&mut file, 64, file_size, default_endian)?;
        if &hd_tag != b"HD" || hd_buf.len() < 36 {
            return Err(CoreError::blf_parse("MDF HDBLOCK 头标识无效".to_string()));
        }
        let first_dg = read_u32(&hd_buf, 4, default_endian);
        let date_str = decode_mdf_text(&hd_buf[18..28], code_page);
        let time_str = decode_mdf_text(&hd_buf[28..36], code_page);
        let start_ts_ns = if hd_buf.len() >= 172 {
            Some(read_u64(&hd_buf, 164, default_endian))
        } else {
            None
        };
        let utc_offset = if hd_buf.len() >= 174 {
            Some(read_i16(&hd_buf, 172, default_endian))
        } else {
            None
        };
        let (start_wall, start_epoch, start_source) =
            resolve_start_time(path, &date_str, &time_str, start_ts_ns, utc_offset);

        let mut groups: Vec<MdfChannelGroup> = Vec::new();
        let mut used_group_names: HashMap<String, usize> = HashMap::new();
        let mut visited_dg: HashSet<u32> = HashSet::new();
        let mut dg_off = first_dg;
        let mut dg_idx = 0usize;

        while dg_off != 0 && visited_dg.insert(dg_off) {
            let Ok((dg_tag, dg_buf)) =
                read_block_endian(&mut file, dg_off as u64, file_size, default_endian)
            else {
                break;
            };
            if &dg_tag != b"DG" || dg_buf.len() < 24 {
                break;
            }
            let next_dg = read_u32(&dg_buf, 4, default_endian);
            let first_cg = read_u32(&dg_buf, 8, default_endian);
            let data_block = read_u32(&dg_buf, 16, default_endian) as u64;
            let num_record_ids = read_u16(&dg_buf, 22, default_endian);

            let mut visited_cg: HashSet<u32> = HashSet::new();
            let mut cg_off = first_cg;
            while cg_off != 0 && visited_cg.insert(cg_off) {
                let Ok((cg_tag, cg_buf)) =
                    read_block_endian(&mut file, cg_off as u64, file_size, default_endian)
                else {
                    break;
                };
                if &cg_tag != b"CG" || cg_buf.len() < 26 {
                    break;
                }
                let next_cg = read_u32(&cg_buf, 4, default_endian);
                let first_cn = read_u32(&cg_buf, 8, default_endian);
                let comment_off = read_u32(&cg_buf, 12, default_endian);
                let record_id = read_u16(&cg_buf, 16, default_endian);
                let record_size = read_u16(&cg_buf, 20, default_endian) as usize;
                let num_records = read_u32(&cg_buf, 22, default_endian) as u64;

                let cg_comment =
                    read_tx_block(&mut file, comment_off, file_size, default_endian, code_page);

                let mut time_ch: Option<MdfChannel> = None;
                let mut data_chs: Vec<MdfChannel> = Vec::new();
                let mut ce_group_hint: Option<String> = None;
                let mut used_sig_names: HashMap<String, usize> = HashMap::new();
                let mut visited_cn: HashSet<u32> = HashSet::new();
                let mut cn_off = first_cn;

                while cn_off != 0 && visited_cn.insert(cn_off) {
                    let Ok((cn_tag, cn_buf)) =
                        read_block_endian(&mut file, cn_off as u64, file_size, default_endian)
                    else {
                        break;
                    };
                    if &cn_tag != b"CN" || cn_buf.len() < 218 {
                        break;
                    }
                    let next_cn = read_u32(&cn_buf, 4, default_endian);
                    let cc_off = read_u32(&cn_buf, 8, default_endian);
                    let ce_off = read_u32(&cn_buf, 12, default_endian);
                    let ch_type = read_u16(&cn_buf, 24, default_endian);
                    let short_name = decode_mdf_text(&cn_buf[26..58], code_page);
                    let desc = decode_mdf_text(&cn_buf[58..186], code_page);
                    let start_bit_off = read_u16(&cn_buf, 186, default_endian) as usize;
                    let num_bits = read_u16(&cn_buf, 188, default_endian);
                    let raw_dtype = read_u16(&cn_buf, 190, default_endian);
                    let range_valid = read_u16(&cn_buf, 192, default_endian) != 0;
                    let cn_min = if range_valid {
                        let v = read_f64(&cn_buf, 194, default_endian);
                        v.is_finite().then_some(v)
                    } else {
                        None
                    };
                    let cn_max = if range_valid {
                        let v = read_f64(&cn_buf, 202, default_endian);
                        v.is_finite().then_some(v)
                    } else {
                        None
                    };
                    let sr = read_f64(&cn_buf, 210, default_endian);
                    let sampling_rate_s = (sr.is_finite() && sr > 0.0).then_some(sr);

                    let long_name = if cn_buf.len() >= 222 {
                        let ln_off = read_u32(&cn_buf, 218, default_endian);
                        read_tx_block(&mut file, ln_off, file_size, default_endian, code_page)
                    } else {
                        None
                    };
                    let display_name = if cn_buf.len() >= 226 {
                        let dn_off = read_u32(&cn_buf, 222, default_endian);
                        read_tx_block(&mut file, dn_off, file_size, default_endian, code_page)
                    } else {
                        None
                    };
                    let add_byte_off = if cn_buf.len() >= 228 {
                        read_u16(&cn_buf, 226, default_endian) as usize
                    } else {
                        0
                    };

                    if ce_group_hint.is_none() && ce_off != 0 {
                        ce_group_hint = read_ce_name(
                            &mut file,
                            ce_off,
                            file_size,
                            default_endian,
                            code_page,
                        );
                    }

                    let Some(data_type) = map_signal_data_type(raw_dtype, default_endian) else {
                        cn_off = next_cn;
                        continue;
                    };
                    if num_bits == 0 || num_bits > 64 {
                        cn_off = next_cn;
                        continue;
                    }

                    let (unit, cc_min, cc_max, conversion) =
                        read_cc_block(&mut file, cc_off, file_size, default_endian, code_page);

                    let base_name = long_name
                        .filter(|s| !s.is_empty())
                        .or_else(|| display_name.filter(|s| !s.is_empty()))
                        .unwrap_or(short_name);
                    let base_name = if base_name.is_empty() {
                        format!("Sig_{}", data_chs.len() + 1)
                    } else {
                        base_name
                    };
                    let is_time = ch_type == 1;
                    let final_name = if is_time {
                        base_name
                    } else {
                        let cnt = used_sig_names.entry(base_name.clone()).or_insert(0);
                        *cnt += 1;
                        if *cnt == 1 {
                            base_name
                        } else {
                            format!("{base_name}_{}", *cnt)
                        }
                    };

                    let channel = MdfChannel {
                        name: final_name,
                        unit,
                        description: desc,
                        is_time,
                        bit_offset: add_byte_off * 8 + start_bit_off,
                        num_bits,
                        data_type,
                        conversion,
                        min: cc_min.or(cn_min),
                        max: cc_max.or(cn_max),
                        sampling_rate_s,
                        is_virtual_master: false,
                        inval_bit_pos: None,
                        all_invalid: false,
                        enum_values: BTreeMap::new(),
                    };
                    if is_time {
                        if time_ch.is_none() {
                            time_ch = Some(channel);
                        }
                    } else {
                        data_chs.push(channel);
                    }
                    cn_off = next_cn;
                }

                if !data_chs.is_empty() {
                    let cg_idx = groups.len();
                    let raw_group = cg_comment
                        .or(ce_group_hint)
                        .or_else(|| {
                            time_ch
                                .as_ref()
                                .and_then(|tc| tc.sampling_rate_s)
                                .map(|sr| format!("{:.0}ms", sr * 1000.0))
                        })
                        .unwrap_or_else(|| format!("Group_{}", cg_idx + 1));
                    let clean_base = clean_group_name(&raw_group, cg_idx);
                    let gcnt = used_group_names.entry(clean_base.clone()).or_insert(0);
                    *gcnt += 1;
                    let group_name = if *gcnt == 1 {
                        clean_base
                    } else {
                        format!("{clean_base}_{}", *gcnt)
                    };

                    let mut cycle_ms = time_ch
                        .as_ref()
                        .and_then(|tc| tc.sampling_rate_s)
                        .or_else(|| data_chs.iter().find_map(|c| c.sampling_rate_s))
                        .map(|sr| sr * 1000.0);

                    // 若元数据未声明采样率且数据已排序且至少有 2 条记录，读取前几条记录估算周期
                    if cycle_ms.is_none()
                        && num_record_ids == 0
                        && data_block > 0
                        && record_size > 0
                        && num_records >= 2
                    {
                        if let Some(ref tc) = time_ch {
                            cycle_ms = estimate_sorted_cycle_ms(
                                &mut file,
                                data_block,
                                file_size,
                                record_size,
                                num_records,
                                tc,
                            );
                        }
                    }

                    groups.push(MdfChannelGroup {
                        dg_index: dg_idx,
                        cg_index: cg_idx,
                        group_name,
                        data_offset: data_block,
                        num_record_ids,
                        record_id,
                        record_size,
                        num_records,
                        time_channel: time_ch,
                        channels: data_chs,
                        cycle_ms,
                        rec_id_size: if num_record_ids > 0 { 1 } else { 0 },
                        inval_bytes: 0,
                        record_id_u64: record_id as u64,
                        data_chunks: Vec::new(),
                    });
                }

                cg_off = next_cg;
            }
            dg_off = next_dg;
            dg_idx += 1;
        }

        Ok(Self {
            path: path.to_path_buf(),
            file_size,
            version_num,
            program_id,
            default_endian,
            code_page,
            start_wall,
            start_epoch,
            start_source,
            groups,
        })
    }

    /// 流式读取指定通道组中选定的若干通道，按批吐出 `(t_global_secs, values_per_selected_channel)`。
    ///
    /// * `t_global_secs = self.start_epoch + t_rel_secs`，与 BLF 统一时间基准完全对齐；
    /// * 支持 `num_record_ids == 0`（已排序）与 `num_record_ids = 1 / 2`（多 CG 混排未排序块）；
    /// * `on_batch` 每次最多收到若干千条样本，内存恒定 O(1)。
    pub fn stream_group_signals<F, B>(
        &self,
        group: &MdfChannelGroup,
        selected_indices: &[usize],
        cancel: &AtomicBool,
        on_bytes: &B,
        mut on_batch: F,
    ) -> Result<u64, CoreError>
    where
        F: FnMut(&[f64], &[Vec<Option<f64>>]) -> Result<(), CoreError>,
        B: Fn(u64),
    {
        if self.version_num >= 400 {
            return crate::mdf4::stream_mdf4_group_signals(
                self,
                group,
                selected_indices,
                cancel,
                on_bytes,
                on_batch,
            );
        }
        if selected_indices.is_empty()
            || group.data_offset == 0
            || group.record_size == 0
            || group.num_records == 0
        {
            return Ok(0);
        }
        let mut file = File::open(&self.path).map_err(|e| {
            CoreError::blf_open(format!("无法读取 DAT/MDF 文件 {}：{e}", self.path.display()))
        })?;
        file.seek(SeekFrom::Start(group.data_offset))
            .map_err(|e| CoreError::blf_parse(format!("MDF 数据块定位失败：{e}")))?;

        let selected_channels: Vec<&MdfChannel> = selected_indices
            .iter()
            .filter_map(|&idx| group.channels.get(idx))
            .collect();
        if selected_channels.is_empty() {
            return Ok(0);
        }

        let fallback_dt = group
            .cycle_ms
            .map(|ms| ms / 1000.0)
            .filter(|dt| dt.is_finite() && *dt > 0.0)
            .unwrap_or(0.01);

        let mut total_emitted = 0u64;
        if group.num_record_ids == 0 {
            let rec_size = group.record_size;
            let recs_per_chunk = (DT_CHUNK_BYTES / rec_size).max(1).min(65536);
            let mut buf = vec![0u8; recs_per_chunk * rec_size];
            let mut remaining = group.num_records;
            let mut rec_idx = 0u64;

            while remaining > 0 {
                if cancel.load(Ordering::Relaxed) {
                    return Err(CoreError::cancelled("已取消：用户在读取 DAT/MDF 阶段取消了任务"));
                }
                let take = (remaining as usize).min(recs_per_chunk);
                let byte_len = take * rec_size;
                let nread = read_up_to(&mut file, &mut buf[..byte_len])?;
                if nread < rec_size {
                    break;
                }
                on_bytes(nread as u64);
                let actual = nread / rec_size;
                let mut times = Vec::with_capacity(actual);
                let mut cols: Vec<Vec<Option<f64>>> = (0..selected_channels.len())
                    .map(|_| Vec::with_capacity(actual))
                    .collect();

                for i in 0..actual {
                    let rec = &buf[i * rec_size..(i + 1) * rec_size];
                    let t_rel = match group.time_channel.as_ref() {
                        Some(tc) => decode_mdf_channel(rec, tc).unwrap_or(rec_idx as f64 * fallback_dt),
                        None => rec_idx as f64 * fallback_dt,
                    };
                    rec_idx += 1;
                    if !t_rel.is_finite() {
                        continue;
                    }
                    times.push(self.start_epoch + t_rel);
                    for (ci, ch) in selected_channels.iter().enumerate() {
                        cols[ci].push(decode_mdf_channel(rec, ch));
                    }
                }
                if !times.is_empty() {
                    total_emitted += times.len() as u64;
                    on_batch(&times, &cols)?;
                }
                remaining = remaining.saturating_sub(actual as u64);
                if actual < take {
                    break;
                }
            }
        } else {
            // 未排序数据块：同一 DG 下多个 CG 按 1 字节 record_id 混排
            let dg_sizes: HashMap<u16, usize> = self
                .groups
                .iter()
                .filter(|g| g.dg_index == group.dg_index)
                .map(|g| (g.record_id, g.record_size))
                .collect();
            let trailing_id = if group.num_record_ids >= 2 { 1usize } else { 0usize };
            let target_id = group.record_id;
            let mut times = Vec::with_capacity(8192);
            let mut cols: Vec<Vec<Option<f64>>> = (0..selected_channels.len())
                .map(|_| Vec::with_capacity(8192))
                .collect();
            let mut seen_target = 0u64;
            let mut id_buf = [0u8; 1];
            let mut scratch = vec![0u8; 4096];

            while seen_target < group.num_records {
                if (seen_target & 0x0FFF) == 0 && cancel.load(Ordering::Relaxed) {
                    return Err(CoreError::cancelled("已取消：用户在读取 DAT/MDF 阶段取消了任务"));
                }
                let n = read_up_to(&mut file, &mut id_buf)?;
                if n == 0 {
                    break;
                }
                let rid = id_buf[0] as u16;
                let Some(&rsize) = dg_sizes.get(&rid) else {
                    break;
                };
                let full_len = rsize + trailing_id;
                if scratch.len() < full_len {
                    scratch.resize(full_len, 0);
                }
                let rn = read_up_to(&mut file, &mut scratch[..full_len])?;
                if rn < full_len {
                    break;
                }
                on_bytes((1 + full_len) as u64);
                if rid == target_id {
                    let rec = &scratch[..rsize];
                    let t_rel = match group.time_channel.as_ref() {
                        Some(tc) => decode_mdf_channel(rec, tc).unwrap_or(seen_target as f64 * fallback_dt),
                        None => seen_target as f64 * fallback_dt,
                    };
                    seen_target += 1;
                    if t_rel.is_finite() {
                        times.push(self.start_epoch + t_rel);
                        for (ci, ch) in selected_channels.iter().enumerate() {
                            cols[ci].push(decode_mdf_channel(rec, ch));
                        }
                    }
                    if times.len() >= 8192 {
                        total_emitted += times.len() as u64;
                        on_batch(&times, &cols)?;
                        times.clear();
                        for c in &mut cols {
                            c.clear();
                        }
                    }
                }
            }
            if !times.is_empty() {
                total_emitted += times.len() as u64;
                on_batch(&times, &cols)?;
            }
        }
        Ok(total_emitted)
    }
}

fn read_up_to(file: &mut File, buf: &mut [u8]) -> Result<usize, CoreError> {
    let mut got = 0usize;
    while got < buf.len() {
        match file.read(&mut buf[got..]) {
            Ok(0) => break,
            Ok(n) => got += n,
            Err(e) => return Err(CoreError::blf_parse(format!("读取 MDF 数据块失败：{e}"))),
        }
    }
    Ok(got)
}

fn estimate_sorted_cycle_ms(
    file: &mut File,
    data_offset: u64,
    file_size: u64,
    record_size: usize,
    num_records: u64,
    time_ch: &MdfChannel,
) -> Option<f64> {
    let probe = (num_records as usize).min(64);
    let need = probe.checked_mul(record_size)?;
    if data_offset + need as u64 > file_size {
        return None;
    }
    file.seek(SeekFrom::Start(data_offset)).ok()?;
    let mut buf = vec![0u8; need];
    file.read_exact(&mut buf).ok()?;
    let mut deltas = Vec::with_capacity(probe.saturating_sub(1));
    let mut prev: Option<f64> = None;
    for i in 0..probe {
        let rec = &buf[i * record_size..(i + 1) * record_size];
        if let Some(t) = decode_mdf_channel(rec, time_ch) {
            if let Some(p) = prev {
                let dt = t - p;
                if dt.is_finite() && dt > 0.0 {
                    deltas.push(dt * 1000.0);
                }
            }
            prev = Some(t);
        }
    }
    if deltas.is_empty() {
        return None;
    }
    deltas.sort_by(f64::total_cmp);
    Some(deltas[deltas.len() / 2])
}

/// 把一组 MDF 3.x 文件的通道组合并成统一的 `MessagePlan` 列表（按组名对齐，跨文件保留并集信号），
/// 供 `scan` / `convert` / `open_plot_session` 统一消费。
pub fn build_mdf_message_plans(files: &[Mdf3File]) -> Vec<MessagePlan> {
    // group_name -> (ordered signal names, signal meta, cycle_ms)
    let mut group_order: Vec<String> = Vec::new();
    let mut group_signals: BTreeMap<String, Vec<SignalPlan>> = BTreeMap::new();
    let mut seen_sigs: BTreeMap<String, HashSet<String>> = BTreeMap::new();

    for mdf in files {
        for g in &mdf.groups {
            if !group_signals.contains_key(&g.group_name) {
                group_order.push(g.group_name.clone());
                group_signals.insert(g.group_name.clone(), Vec::new());
                seen_sigs.insert(g.group_name.clone(), HashSet::new());
            }
            let sig_vec = group_signals.get_mut(&g.group_name).unwrap();
            let sig_set = seen_sigs.get_mut(&g.group_name).unwrap();
            for ch in &g.channels {
                if sig_set.insert(ch.name.clone()) {
                    let (order, is_signed, val_type) = match ch.data_type {
                        MdfDataType::Unsigned(e) => (
                            if e == Endian::Little {
                                ByteOrder::Intel
                            } else {
                                ByteOrder::Motorola
                            },
                            false,
                            SignalValueType::Integer,
                        ),
                        MdfDataType::Signed(e) => (
                            if e == Endian::Little {
                                ByteOrder::Intel
                            } else {
                                ByteOrder::Motorola
                            },
                            true,
                            SignalValueType::Integer,
                        ),
                        MdfDataType::Float32(e) => (
                            if e == Endian::Little {
                                ByteOrder::Intel
                            } else {
                                ByteOrder::Motorola
                            },
                            true,
                            SignalValueType::IeeeFloat32,
                        ),
                        MdfDataType::Float64(e) => (
                            if e == Endian::Little {
                                ByteOrder::Intel
                            } else {
                                ByteOrder::Motorola
                            },
                            true,
                            SignalValueType::IeeeDouble64,
                        ),
                    };
                    let (factor, offset) = ch.conversion.linear_factor_offset();
                    sig_vec.push(SignalPlan {
                        name: ch.name.clone(),
                        start_bit: ch.bit_offset as u32,
                        bit_len: ch.num_bits as u32,
                        order,
                        is_signed,
                        value_type: val_type,
                        factor,
                        offset,
                        unit: ch.unit.clone(),
                        min: ch.min,
                        max: ch.max,
                        mux_rule: None,
                        enum_values: ch
                            .enum_values
                            .iter()
                            .map(|(&k, v)| (k, v.clone()))
                            .collect(),
                        comment: if ch.description.is_empty() {
                            None
                        } else {
                            Some(ch.description.clone())
                        },
                    });
                }
            }
        }
    }

    let mut out = Vec::with_capacity(group_order.len());
    for (idx, gname) in group_order.into_iter().enumerate() {
        let signals = group_signals.remove(&gname).unwrap_or_default();
        if signals.is_empty() {
            continue;
        }
        out.push(MessagePlan {
            channel: MDF_VIRTUAL_CHANNEL,
            frame_id: MDF_FRAME_ID_BASE + idx as u32,
            name: gname,
            is_fd: false,
            signals,
        });
    }
    out
}

#[cfg(test)]
pub mod test_fixture {
    //! 构造严格合规的 ASAM MDF 3.20 合成 `.dat` 文件，供单元测试与端到端集成测试使用。
    use super::*;
    use std::io::Write;

    pub struct SynthSignalSpec {
        pub name: String,
        pub unit: String,
        pub data_type: u16, // 0=u_le, 1=i_le, 2=f32_le, 3=f64_le, 9=u_be, 10=i_be
        pub num_bits: u16,
        pub linear: Option<(f64, f64)>, // (offset, factor)
        pub rational: Option<[f64; 6]>,
        pub values: Vec<f64>, // raw values (cast to integer/float per data_type)
    }

    pub struct SynthGroupSpec {
        pub name: String,
        pub times_s: Vec<f64>,
        pub sampling_rate_s: f64,
        pub signals: Vec<SynthSignalSpec>,
    }

    fn write_tx(buf: &mut Vec<u8>, text: &str) -> u32 {
        let off = buf.len() as u32;
        let bytes = text.as_bytes();
        let size = (4 + bytes.len() + 1) as u16;
        buf.extend_from_slice(b"TX");
        buf.extend_from_slice(&size.to_le_bytes());
        buf.extend_from_slice(bytes);
        buf.push(0);
        off
    }

    fn write_cc(buf: &mut Vec<u8>, unit: &str, linear: Option<(f64, f64)>, rational: Option<[f64; 6]>) -> u32 {
        let off = buf.len() as u32;
        let (conv_type, size_info, extra_bytes): (u16, u16, Vec<u8>) = if let Some((p1, p2)) = linear {
            let mut ex = Vec::with_capacity(16);
            ex.extend_from_slice(&p1.to_le_bytes());
            ex.extend_from_slice(&p2.to_le_bytes());
            (0, 2, ex)
        } else if let Some(p) = rational {
            let mut ex = Vec::with_capacity(48);
            for v in p {
                ex.extend_from_slice(&v.to_le_bytes());
            }
            (9, 6, ex)
        } else {
            (65535, 0, Vec::new())
        };
        let block_size = (46 + extra_bytes.len()) as u16;
        buf.extend_from_slice(b"CC");
        buf.extend_from_slice(&block_size.to_le_bytes());
        buf.extend_from_slice(&0u16.to_le_bytes()); // phys_range_valid
        buf.extend_from_slice(&0.0f64.to_le_bytes());
        buf.extend_from_slice(&0.0f64.to_le_bytes());
        let mut unit_arr = [0u8; 20];
        let ub = unit.as_bytes();
        let ulen = ub.len().min(19);
        unit_arr[..ulen].copy_from_slice(&ub[..ulen]);
        buf.extend_from_slice(&unit_arr);
        buf.extend_from_slice(&conv_type.to_le_bytes());
        buf.extend_from_slice(&size_info.to_le_bytes());
        buf.extend_from_slice(&extra_bytes);
        off
    }

    /// 生成标准 MDF 3.20 `.dat` 文件（含 HDBLOCK 日期时间与可选 UTC 纳秒时间戳）。
    pub fn write_synthetic_mdf3(
        path: &Path,
        date_dd_mm_yyyy: &str,
        time_hh_mm_ss: &str,
        start_timestamp_ns: u64,
        utc_offset_hours: i16,
        groups: &[SynthGroupSpec],
    ) {
        let mut buf: Vec<u8> = Vec::new();
        // 1) IDBLOCK (64 bytes)
        buf.extend_from_slice(b"MDF     ");
        buf.extend_from_slice(b"3.20    ");
        buf.extend_from_slice(b"INCA    ");
        buf.extend_from_slice(&0u16.to_le_bytes()); // LE
        buf.extend_from_slice(&0u16.to_le_bytes()); // IEEE754
        buf.extend_from_slice(&320u16.to_le_bytes()); // version 320
        buf.extend_from_slice(&65001u16.to_le_bytes()); // UTF-8
        buf.resize(64, 0);

        // 2) HDBLOCK (208 bytes at offset 64)
        let hd_off = buf.len();
        buf.extend_from_slice(b"HD");
        buf.extend_from_slice(&208u16.to_le_bytes());
        let hd_first_dg_pos = buf.len();
        buf.extend_from_slice(&0u32.to_le_bytes()); // first_dg placeholder
        buf.extend_from_slice(&0u32.to_le_bytes()); // comment
        buf.extend_from_slice(&0u32.to_le_bytes()); // program
        buf.extend_from_slice(&(groups.len() as u16).to_le_bytes());
        let mut d_arr = [0u8; 10];
        let db = date_dd_mm_yyyy.as_bytes();
        d_arr[..db.len().min(10)].copy_from_slice(&db[..db.len().min(10)]);
        buf.extend_from_slice(&d_arr);
        let mut t_arr = [0u8; 8];
        let tb = time_hh_mm_ss.as_bytes();
        t_arr[..tb.len().min(8)].copy_from_slice(&tb[..tb.len().min(8)]);
        buf.extend_from_slice(&t_arr);
        buf.resize(hd_off + 164, 0);
        buf.extend_from_slice(&start_timestamp_ns.to_le_bytes());
        buf.extend_from_slice(&utc_offset_hours.to_le_bytes());
        buf.resize(hd_off + 208, 0);

        let mut prev_dg_next_pos: Option<usize> = None;
        for g in groups {
            let dg_off = buf.len() as u32;
            if let Some(pos) = prev_dg_next_pos {
                buf[pos..pos + 4].copy_from_slice(&dg_off.to_le_bytes());
            } else {
                buf[hd_first_dg_pos..hd_first_dg_pos + 4].copy_from_slice(&dg_off.to_le_bytes());
            }
            // DGBLOCK (28 bytes)
            buf.extend_from_slice(b"DG");
            buf.extend_from_slice(&28u16.to_le_bytes());
            let dg_next_pos = buf.len();
            buf.extend_from_slice(&0u32.to_le_bytes());
            let dg_first_cg_pos = buf.len();
            buf.extend_from_slice(&0u32.to_le_bytes());
            buf.extend_from_slice(&0u32.to_le_bytes()); // trigger
            let dg_data_pos = buf.len();
            buf.extend_from_slice(&0u32.to_le_bytes());
            buf.extend_from_slice(&1u16.to_le_bytes()); // num_cgs
            buf.extend_from_slice(&0u16.to_le_bytes()); // num_record_ids (sorted)
            buf.extend_from_slice(&0u32.to_le_bytes()); // reserved
            prev_dg_next_pos = Some(dg_next_pos);

            // Compute record layout: time f64 (8B) + each signal
            let mut offsets: Vec<usize> = Vec::with_capacity(g.signals.len());
            let mut cursor_bytes = 8usize;
            for sig in &g.signals {
                offsets.push(cursor_bytes);
                cursor_bytes += ((sig.num_bits as usize) + 7) / 8;
            }
            let record_size = cursor_bytes as u16;
            let num_records = g.times_s.len() as u32;

            let cg_comment_off = write_tx(&mut buf, &g.name);
            let cg_off = buf.len() as u32;
            buf[dg_first_cg_pos..dg_first_cg_pos + 4].copy_from_slice(&cg_off.to_le_bytes());

            // CGBLOCK (26 bytes)
            buf.extend_from_slice(b"CG");
            buf.extend_from_slice(&26u16.to_le_bytes());
            buf.extend_from_slice(&0u32.to_le_bytes()); // next_cg
            let cg_first_cn_pos = buf.len();
            buf.extend_from_slice(&0u32.to_le_bytes());
            buf.extend_from_slice(&cg_comment_off.to_le_bytes());
            buf.extend_from_slice(&1u16.to_le_bytes()); // record_id
            buf.extend_from_slice(&((1 + g.signals.len()) as u16).to_le_bytes());
            buf.extend_from_slice(&record_size.to_le_bytes());
            buf.extend_from_slice(&num_records.to_le_bytes());

            // Helper to append CNBLOCK (228 bytes)
            let mut prev_cn_next_pos: Option<usize> = None;
            let mut append_cn = |buf: &mut Vec<u8>,
                                 ch_type: u16,
                                 name: &str,
                                 byte_off: usize,
                                 num_bits: u16,
                                 dtype: u16,
                                 cc_off: u32,
                                 sr: f64| {
                let long_off = write_tx(buf, name);
                let cn_off = buf.len() as u32;
                if let Some(pos) = prev_cn_next_pos {
                    buf[pos..pos + 4].copy_from_slice(&cn_off.to_le_bytes());
                } else {
                    buf[cg_first_cn_pos..cg_first_cn_pos + 4].copy_from_slice(&cn_off.to_le_bytes());
                }
                let start = buf.len();
                buf.extend_from_slice(b"CN");
                buf.extend_from_slice(&228u16.to_le_bytes());
                let next_pos = buf.len();
                buf.extend_from_slice(&0u32.to_le_bytes()); // next_cn
                buf.extend_from_slice(&cc_off.to_le_bytes()); // conversion
                buf.extend_from_slice(&0u32.to_le_bytes()); // source_ext
                buf.extend_from_slice(&0u32.to_le_bytes()); // dependency
                buf.extend_from_slice(&0u32.to_le_bytes()); // comment
                buf.extend_from_slice(&ch_type.to_le_bytes());
                let mut sn = [0u8; 32];
                let sb = name.as_bytes();
                sn[..sb.len().min(31)].copy_from_slice(&sb[..sb.len().min(31)]);
                buf.extend_from_slice(&sn);
                buf.extend_from_slice(&[0u8; 128]); // description
                let bit_off_low = ((byte_off % 8192) * 8) as u16;
                let add_byte_off = ((byte_off / 8192) * 8192) as u16;
                buf.extend_from_slice(&bit_off_low.to_le_bytes());
                buf.extend_from_slice(&num_bits.to_le_bytes());
                buf.extend_from_slice(&dtype.to_le_bytes());
                buf.extend_from_slice(&0u16.to_le_bytes()); // range_valid
                buf.extend_from_slice(&0.0f64.to_le_bytes());
                buf.extend_from_slice(&0.0f64.to_le_bytes());
                buf.extend_from_slice(&sr.to_le_bytes());
                buf.extend_from_slice(&long_off.to_le_bytes());
                buf.extend_from_slice(&0u32.to_le_bytes()); // display_name
                buf.extend_from_slice(&add_byte_off.to_le_bytes());
                assert_eq!(buf.len() - start, 228);
                prev_cn_next_pos = Some(next_pos);
            };

            let time_cc = write_cc(&mut buf, "s", None, None);
            append_cn(&mut buf, 1, "time", 0, 64, 3, time_cc, g.sampling_rate_s);

            for (idx, sig) in g.signals.iter().enumerate() {
                let cc_off = write_cc(&mut buf, &sig.unit, sig.linear, sig.rational);
                append_cn(
                    &mut buf,
                    0,
                    &sig.name,
                    offsets[idx],
                    sig.num_bits,
                    sig.data_type,
                    cc_off,
                    g.sampling_rate_s,
                );
            }

            // Data block
            let data_off = buf.len() as u32;
            buf[dg_data_pos..dg_data_pos + 4].copy_from_slice(&data_off.to_le_bytes());
            for (ri, &t) in g.times_s.iter().enumerate() {
                buf.extend_from_slice(&t.to_le_bytes());
                for sig in &g.signals {
                    let v = sig.values.get(ri).copied().unwrap_or(0.0);
                    match (sig.data_type, sig.num_bits) {
                        (0, 8) | (13, 8) => buf.push(v as u8),
                        (0, 16) | (13, 16) => buf.extend_from_slice(&(v as u16).to_le_bytes()),
                        (1, 16) | (14, 16) => buf.extend_from_slice(&(v as i16).to_le_bytes()),
                        (9, 16) => buf.extend_from_slice(&(v as u16).to_be_bytes()),
                        (10, 16) => buf.extend_from_slice(&(v as i16).to_be_bytes()),
                        (0, 32) | (13, 32) => buf.extend_from_slice(&(v as u32).to_le_bytes()),
                        (2, 32) | (15, 32) => buf.extend_from_slice(&(v as f32).to_le_bytes()),
                        (3, 64) | (16, 64) => buf.extend_from_slice(&v.to_le_bytes()),
                        _ => {
                            let nbytes = ((sig.num_bits as usize) + 7) / 8;
                            buf.extend(std::iter::repeat(0u8).take(nbytes));
                        }
                    }
                }
            }
        }

        let mut f = File::create(path).expect("create synthetic dat");
        f.write_all(&buf).expect("write synthetic dat");
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use chrono::NaiveDate;
    use test_fixture::{write_synthetic_mdf3, SynthGroupSpec, SynthSignalSpec};

    #[test]
    fn parses_synthetic_inca_dat_start_time_and_conversions() {
        let dir = tempfile::tempdir().expect("tempdir");
        let dat = dir.path().join("ecu_calib.dat");
        // 2026-12-08 14:30:00.250 本地 (+8) => UTC = 2026-12-08 06:30:00.250
        let utc_secs = NaiveDate::from_ymd_opt(2026, 12, 8)
            .unwrap()
            .and_hms_opt(6, 30, 0)
            .unwrap()
            .and_utc()
            .timestamp() as u64;
        let start_ns = utc_secs * 1_000_000_000 + 250_000_000;

        write_synthetic_mdf3(
            &dat,
            "08:12:2026",
            "14:30:00",
            start_ns,
            8,
            &[
                SynthGroupSpec {
                    name: "10ms".to_string(),
                    times_s: vec![0.0, 0.01, 0.02, 0.03],
                    sampling_rate_s: 0.01,
                    signals: vec![
                        SynthSignalSpec {
                            name: "Eng_nEng10ms_u16_VeryLongIncaVariableName".to_string(),
                            unit: "rpm".to_string(),
                            data_type: 0,
                            num_bits: 16,
                            linear: Some((0.0, 0.5)), // raw * 0.5
                            rational: None,
                            values: vec![2000.0, 2400.0, 3000.0, 3600.0],
                        },
                        SynthSignalSpec {
                            name: "Coolant_T".to_string(),
                            unit: "°C".to_string(),
                            data_type: 10, // Big Endian signed 16-bit
                            num_bits: 16,
                            linear: Some((-40.0, 0.1)),
                            rational: None,
                            values: vec![800.0, 850.0, 900.0, 950.0], // 40, 45, 50, 55 °C
                        },
                    ],
                },
                SynthGroupSpec {
                    name: "100ms".to_string(),
                    times_s: vec![0.0, 0.1],
                    sampling_rate_s: 0.1,
                    signals: vec![SynthSignalSpec {
                        name: "Batt_U".to_string(),
                        unit: "V".to_string(),
                        data_type: 2, // f32 LE
                        num_bits: 32,
                        linear: None,
                        rational: Some([0.0, 1.0, 0.2, 0.0, 0.0, 1.0]), // x + 0.2
                        values: vec![12.0, 12.5],
                    }],
                },
            ],
        );

        assert!(is_mdf3_path(&dat));
        let mdf = Mdf3File::open(&dat).expect("open dat");
        assert_eq!(mdf.start_source, StartTimeSource::HdTimestamp);
        let wc = mdf.start_wall.as_ref().expect("wall clock");
        assert_eq!(
            (wc.year, wc.month, wc.day, wc.hour, wc.minute, wc.second, wc.millis),
            (2026, 12, 8, 14, 30, 0, 250)
        );
        assert_eq!(mdf.groups.len(), 2);
        assert_eq!(mdf.groups[0].group_name, "10ms");
        assert_eq!(
            mdf.groups[0].channels[0].name,
            "Eng_nEng10ms_u16_VeryLongIncaVariableName"
        );
        assert_eq!(mdf.groups[0].channels[1].unit, "°C");

        let cancel = AtomicBool::new(false);
        let mut got_t = Vec::new();
        let mut got_rpm = Vec::new();
        let mut got_temp = Vec::new();
        mdf.stream_group_signals(&mdf.groups[0], &[0, 1], &cancel, &|_| {}, |ts, cols| {
            got_t.extend_from_slice(ts);
            got_rpm.extend(cols[0].iter().map(|v| v.unwrap()));
            got_temp.extend(cols[1].iter().map(|v| v.unwrap()));
            Ok(())
        })
        .expect("stream group 0");

        assert_eq!(got_t.len(), 4);
        assert!((got_t[0] - mdf.start_epoch).abs() < 1e-6);
        assert!((got_t[3] - (mdf.start_epoch + 0.03)).abs() < 1e-6);
        assert_eq!(got_rpm, vec![1000.0, 1200.0, 1500.0, 1800.0]);
        assert!((got_temp[0] - 40.0).abs() < 1e-6);
        assert!((got_temp[3] - 55.0).abs() < 1e-6);

        let mut got_u = Vec::new();
        mdf.stream_group_signals(&mdf.groups[1], &[0], &cancel, &|_| {}, |_ts, cols| {
            got_u.extend(cols[0].iter().map(|v| v.unwrap()));
            Ok(())
        })
        .expect("stream group 1");
        assert!((got_u[0] - 12.2).abs() < 1e-5);
        assert!((got_u[1] - 12.7).abs() < 1e-5);
    }

    #[test]
    fn falls_back_to_file_metadata_when_hd_time_invalid() {
        let dir = tempfile::tempdir().expect("tempdir");
        let dat = dir.path().join("no_hd_time.dat");
        write_synthetic_mdf3(
            &dat,
            "01:01:1980",
            "00:00:00",
            0,
            0,
            &[SynthGroupSpec {
                name: "Fast".to_string(),
                times_s: vec![0.0, 0.05],
                sampling_rate_s: 0.05,
                signals: vec![SynthSignalSpec {
                    name: "SigA".to_string(),
                    unit: "".to_string(),
                    data_type: 3,
                    num_bits: 64,
                    linear: None,
                    rational: None,
                    values: vec![1.0, 2.0],
                }],
            }],
        );
        let mdf = Mdf3File::open(&dat).expect("open dat");
        assert_eq!(mdf.start_source, StartTimeSource::FileMetadata);
        assert!(mdf.start_wall.is_some());
        assert!(mdf.start_epoch > 1_000_000_000.0);
    }

    #[test]
    fn end_to_end_dat_cache_plot_session_and_csv_export_with_absolute_time() {
        use crate::decoder::{process_mdf3_file_cancellable, read_file_timing, DecodePlan, Selection, ShardSink};
        use crate::exporter::{export, ExportFormat, ExportOptions, FillPolicy, TimeFormat};
        use crate::plot_session::{open_session_cancellable, SessionConfig};

        let dir = tempfile::tempdir().expect("tempdir");
        let dat1 = dir.path().join("run1.dat");
        let dat2 = dir.path().join("run2.dat");
        // run1: 2026-12-08 14:30:00.250 (+8) -> UTC 06:30:00.250
        let utc1 = NaiveDate::from_ymd_opt(2026, 12, 8)
            .unwrap()
            .and_hms_opt(6, 30, 0)
            .unwrap()
            .and_utc()
            .timestamp() as u64;
        // run2: 2026-12-08 14:31:00.250 (+8) -> 60s later
        let utc2 = utc1 + 60;

        write_synthetic_mdf3(
            &dat1,
            "08:12:2026",
            "14:30:00",
            utc1 * 1_000_000_000 + 250_000_000,
            8,
            &[SynthGroupSpec {
                name: "10ms".to_string(),
                times_s: vec![0.0, 0.01, 0.02],
                sampling_rate_s: 0.01,
                signals: vec![
                    SynthSignalSpec {
                        name: "Eng_RPM".to_string(),
                        unit: "rpm".to_string(),
                        data_type: 0,
                        num_bits: 16,
                        linear: Some((0.0, 1.0)),
                        rational: None,
                        values: vec![1000.0, 1500.0, 2000.0],
                    },
                    SynthSignalSpec {
                        name: "Eng_Temp".to_string(),
                        unit: "°C".to_string(),
                        data_type: 1,
                        num_bits: 16,
                        linear: Some((-40.0, 0.1)),
                        rational: None,
                        values: vec![900.0, 950.0, 1000.0], // 50, 55, 60 °C
                    },
                ],
            }],
        );
        write_synthetic_mdf3(
            &dat2,
            "08:12:2026",
            "14:31:00",
            utc2 * 1_000_000_000 + 250_000_000,
            8,
            &[SynthGroupSpec {
                name: "10ms".to_string(),
                times_s: vec![0.0, 0.01],
                sampling_rate_s: 0.01,
                signals: vec![
                    SynthSignalSpec {
                        name: "Eng_RPM".to_string(),
                        unit: "rpm".to_string(),
                        data_type: 0,
                        num_bits: 16,
                        linear: Some((0.0, 1.0)),
                        rational: None,
                        values: vec![2500.0, 3000.0],
                    },
                    SynthSignalSpec {
                        name: "Eng_Temp".to_string(),
                        unit: "°C".to_string(),
                        data_type: 1,
                        num_bits: 16,
                        linear: Some((-40.0, 0.1)),
                        rational: None,
                        values: vec![1050.0, 1100.0], // 65, 70 °C
                    },
                ],
            }],
        );

        // 1) PlotSession + Absolute time + T-Y view + X-Y series
        let session = open_session_cancellable(
            SessionConfig {
                blf_paths: vec![dat1.clone(), dat2.clone()],
                dbc_by_channel: BTreeMap::new(),
                selection: Selection::default(),
                time_format: TimeFormat::Absolute,
                cache_dir: dir.path().join("cache"),
                cache_budget_mb: 64,
            },
            &|_| {},
            &|_| {},
            &|| false,
            &[],
            &|_| {},
        )
        .expect("open mdf plot session");

        let (added, pending) = session
            .add_signals_for_test(&[
                "ch100/10ms/Eng_RPM".to_string(),
                "ch100/10ms/Eng_Temp".to_string(),
            ])
            .expect("add_signals");
        assert_eq!((added, pending), (2, 0));

        let (n_series, t_min_str, t_max_str) =
            session.compute_view_for_test(0.0, 61.0, 200).expect("view");
        assert_eq!(n_series, 2);
        assert!(
            t_min_str.as_deref().unwrap_or("").starts_with("2026-12-08 14:30:00.25"),
            "unexpected t_min_str: {:?}",
            t_min_str
        );
        assert!(
            t_max_str.as_deref().unwrap_or("").starts_with("2026-12-08 14:31:00.26"),
            "unexpected t_max_str: {:?}",
            t_max_str
        );
        let xy = session
            .compute_xy_for_test(
                "ch100/10ms/Eng_RPM",
                &["ch100/10ms/Eng_Temp".to_string()],
                0.0,
                61.0,
                "zoh",
                1000,
                800,
                600,
            )
            .expect("xy series");
        assert_eq!(xy.len(), 1);
        assert_eq!(xy[0].1.len(), 5);
        assert!((xy[0].1[0] - 1000.0).abs() < 1e-6);
        assert!((xy[0].2[4] - 70.0).abs() < 1e-6);

        // 2) Convert & CSV export with TimeFormat::Absolute
        let mdf1 = Mdf3File::open(&dat1).unwrap();
        let mdf2 = Mdf3File::open(&dat2).unwrap();
        let mut plan = DecodePlan::build_lenient(&BTreeMap::new(), &Selection::default()).0;
        plan.extend_messages(build_mdf_message_plans(&[mdf1, mdf2]));
        let sink = ShardSink::new(dir.path().join("tmp")).expect("sink");
        let cancel = AtomicBool::new(false);
        process_mdf3_file_cancellable(&dat1, &plan, &sink, 8 * 1024 * 1024, &cancel, &|_| {})
            .expect("decode dat1");
        process_mdf3_file_cancellable(&dat2, &plan, &sink, 8 * 1024 * 1024, &cancel, &|_| {})
            .expect("decode dat2");

        let out_dir = dir.path().join("out");
        let opts = ExportOptions {
            split_by_message: true,
            resample_hz: None,
            format: ExportFormat::Csv,
            out_dir: out_dir.clone(),
            excel_row_limit: 1_000_000,
            fill_policy: FillPolicy::None,
            ffill_max_gap_ms: None,
            time_format: TimeFormat::Absolute,
            global_min: sink.global_min(),
            file_timings: vec![read_file_timing(&dat1), read_file_timing(&dat2)],
        };
        let report = export(&sink.into_tables(), &opts, &|_| {}).expect("export csv");
        assert_eq!(report.tables.len(), 1);
        assert_eq!(report.tables[0].rows, 5);
        let csv_text = std::fs::read_to_string(&report.tables[0].path).expect("read csv");
        assert!(csv_text.contains("2026-12-08 14:30:00.250000"), "csv={csv_text}");
        assert!(csv_text.contains("2026-12-08 14:31:00.260000"), "csv={csv_text}");
        assert!(csv_text.contains("1000") && csv_text.contains("70"), "csv={csv_text}");
    }
}
