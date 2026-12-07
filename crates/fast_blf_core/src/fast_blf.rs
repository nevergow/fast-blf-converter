//! 高速零分配并行 BLF 流式读取器。
//!
//! 相比 `blf_asc::BlfReader` 的主要优化：
//! 1. 使用 256 KiB `BufReader` 顺序读取 `LOG_CONTAINER`，避免逐对象小系统调用；
//! 2. 按有界批次（单批压缩数据上限 8~16 MiB）收集多个容器后，用 Rayon 多核并行 zlib 解压
//!    —— 即使只有 1~2 个超大 4 GB BLF 文件也能跑满多核，同时把瞬时内存严格封顶；
//! 3. 逐帧回调采用栈上借用切片 [`FastCanFrame`]，**每帧零堆分配**（省去 4 GB BLF 上亿次
//!    `Vec<u8>` malloc/free 与 `VecDeque<Message>` 物化）；
//! 4. 精确上报已读取磁盘字节增量，供 `ProgressThrottle` 输出平滑单调的字节级进度；
//! 5. 在每批边界检查 `abort()`，确保取消操作毫秒级响应。

use std::fs::File;
use std::io::{BufReader, Read};
use std::path::Path;

use chrono::{TimeZone, Utc};
use flate2::read::ZlibDecoder;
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
/// 单批压缩容器总字节上限（串行单文件模式 / 帧缓存模式）。
const BATCH_BYTES_SINGLE_FILE: usize = 16 * 1024 * 1024;
/// 单批压缩容器总字节上限（多文件外层已并行模式，收紧峰值内存）。
const BATCH_BYTES_MULTI_FILE: usize = 4 * 1024 * 1024;
/// 单批最多容器数。
const BATCH_MAX_CONTAINERS: usize = 64;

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
        _ => Ok(Vec::new()),
    }
}

/// 流式解析单个 BLF 文件：
///
/// * `parallel_decompress`: 为 true 时同一批次内多个容器用 Rayon 并行解压；
/// * `on_bytes`: 每读完一批压缩容器时回调本批新增读取的磁盘字节数；
/// * `abort`: 返回 true 时立即中止并返回 `aborted = true`；
/// * `on_frame`: 每帧调用一次；返回 `Err(E)` 时中止并透传错误。
pub fn stream_blf_frames<E>(
    path: &Path,
    parallel_decompress: bool,
    on_bytes: &dyn Fn(u64),
    abort: &dyn Fn() -> bool,
    mut on_frame: impl FnMut(&FastCanFrame<'_>) -> Result<(), E>,
) -> Result<FastBlfSummary, Result<String, E>> {
    let file = File::open(path).map_err(|e| Ok(format!("io error: {e}")))?;
    let mut reader = BufReader::with_capacity(256 * 1024, file);

    let mut header = [0u8; FILE_HEADER_STRUCT_SIZE];
    match read_exact_or_eof(&mut reader, &mut header) {
        Ok(true) => {}
        Ok(false) => return Err(Ok("parse error: empty file".to_string())),
        Err(e) => return Err(Ok(e)),
    }
    if &header[0..4] != b"LOGG" {
        return Err(Ok("parse error: unexpected file signature".to_string()));
    }
    let header_size = read_u32_le(&header, 4).map_err(Ok)? as usize;
    if header_size < FILE_HEADER_STRUCT_SIZE {
        return Err(Ok("parse error: invalid header size".to_string()));
    }

    let mut start_systemtime = [0u16; 8];
    for (i, slot) in start_systemtime.iter_mut().enumerate() {
        *slot = read_u16_le(&header, 40 + i * 2).map_err(Ok)?;
    }
    let start_timestamp = systemtime_to_timestamp(start_systemtime);

    if header_size > FILE_HEADER_STRUCT_SIZE {
        let skip_len = header_size - FILE_HEADER_STRUCT_SIZE;
        let mut skip = vec![0u8; skip_len];
        reader
            .read_exact(&mut skip)
            .map_err(|e| Ok(format!("io error: {e}")))?;
    }
    on_bytes(header_size as u64);

    let batch_byte_limit = if parallel_decompress {
        BATCH_BYTES_SINGLE_FILE
    } else {
        BATCH_BYTES_MULTI_FILE
    };

    let mut tail: Vec<u8> = Vec::new();
    let mut combined: Vec<u8> = Vec::new();
    let mut pad_buf = [0u8; 4];
    let mut base = [0u8; OBJ_HEADER_BASE_SIZE];
    let mut eof = false;

    while !eof {
        if abort() {
            return Ok(FastBlfSummary {
                parse_error: None,
                aborted: true,
            });
        }

        // 1) 顺序读取一批压缩容器（严格限制本批压缩总字节数）
        let mut batch: Vec<RawContainer> = Vec::with_capacity(16);
        let mut batch_compressed_bytes = 0usize;
        let mut batch_disk_bytes = 0u64;
        let mut read_err: Option<String> = None;

        while batch.len() < BATCH_MAX_CONTAINERS && batch_compressed_bytes < batch_byte_limit {
            match read_exact_or_eof(&mut reader, &mut base) {
                Ok(true) => {}
                Ok(false) => {
                    eof = true;
                    break;
                }
                Err(e) => {
                    read_err = Some(e);
                    eof = true;
                    break;
                }
            }
            if &base[0..4] != b"LOBJ" {
                read_err = Some("parse error: unexpected object signature".to_string());
                eof = true;
                break;
            }
            let obj_size = match read_u32_le(&base, 8) {
                Ok(v) => v as usize,
                Err(e) => {
                    read_err = Some(e);
                    eof = true;
                    break;
                }
            };
            let obj_type = match read_u32_le(&base, 12) {
                Ok(v) => v,
                Err(e) => {
                    read_err = Some(e);
                    eof = true;
                    break;
                }
            };
            if obj_size < OBJ_HEADER_BASE_SIZE {
                read_err = Some("parse error: invalid object size".to_string());
                eof = true;
                break;
            }
            let data_len = obj_size - OBJ_HEADER_BASE_SIZE;
            let padding = obj_size % 4;
            batch_disk_bytes = batch_disk_bytes.saturating_add((obj_size + padding) as u64);

            if obj_type != LOG_CONTAINER {
                // 非容器对象直接跳过，不保留大缓冲
                let mut rem = data_len + padding;
                let mut discard = [0u8; 4096];
                let mut failed = false;
                while rem > 0 {
                    let take = rem.min(discard.len());
                    if let Err(e) = reader.read_exact(&mut discard[..take]) {
                        read_err = Some(format!("io error: {e}"));
                        eof = true;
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
                eof = true;
                break;
            }

            let mut container_hdr = [0u8; LOG_CONTAINER_SIZE];
            if let Err(e) = reader.read_exact(&mut container_hdr) {
                read_err = Some(format!("io error: {e}"));
                eof = true;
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
                eof = true;
                break;
            }
            if padding != 0 {
                if let Err(e) = reader.read_exact(&mut pad_buf[..padding]) {
                    read_err = Some(format!("io error: {e}"));
                    eof = true;
                    break;
                }
            }

            if method == NO_COMPRESSION || method == ZLIB_DEFLATE {
                batch_compressed_bytes = batch_compressed_bytes.saturating_add(payload_len);
                batch.push(RawContainer {
                    method,
                    uncompressed_hint,
                    payload,
                });
            }
        }

        if batch_disk_bytes > 0 {
            on_bytes(batch_disk_bytes);
        }

        if batch.is_empty() {
            if let Some(err) = read_err {
                return Ok(FastBlfSummary {
                    parse_error: Some(err),
                    aborted: false,
                });
            }
            break;
        }

        // 2) 并行（或顺序）解压本批容器
        let decompressed: Vec<Result<Vec<u8>, String>> = if parallel_decompress && batch.len() > 1 {
            batch.into_par_iter().map(decompress_container).collect()
        } else {
            batch.into_iter().map(decompress_container).collect()
        };

        // 3) 按原始顺序逐容器零拷贝解析 CAN 帧并交付回调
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

            // 仅当存在跨容器 tail 时才拼接；绝大多数容器 tail 为空，零拷贝直接扫描 chunk！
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

            if let Some(err) = parse_buffer_frames(
                slice,
                start_timestamp,
                &mut tail,
                &mut on_frame,
            )? {
                return Ok(FastBlfSummary {
                    parse_error: Some(err),
                    aborted: false,
                });
            }
        }

        if let Some(err) = read_err {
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

/// 扫描单个解压后的缓冲区，遇到不完整尾部写入 `tail`；返回 `Ok(Some(parse_err))` 或 `Err(Err(callback_err))`。
fn parse_buffer_frames<E>(
    buffer: &[u8],
    start_timestamp: f64,
    tail: &mut Vec<u8>,
    on_frame: &mut impl FnMut(&FastCanFrame<'_>) -> Result<(), E>,
) -> Result<Option<String>, Result<String, E>> {
    let mut pos = 0usize;
    let max_pos = buffer.len();
    let mut fd64_pad = [0u8; 64];

    loop {
        let tail_start = pos;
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
        let obj_start = match found {
            Some(v) => v,
            None => {
                if pos + 8 > max_pos {
                    tail.clear();
                    tail.extend_from_slice(&buffer[tail_start..]);
                    break;
                }
                return Ok(Some("parse error: could not find next object".to_string()));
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
                on_frame(&frame).map_err(Err)?;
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
                on_frame(&frame).map_err(Err)?;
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
                on_frame(&frame).map_err(Err)?;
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
                let data_slice: &[u8] =
                    if msg_data_offset + data_field_length <= buffer.len()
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
                on_frame(&frame).map_err(Err)?;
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
        let summary = stream_blf_frames::<()>(
            &path,
            true,
            &|b| {
                bytes_acc.fetch_add(b, std::sync::atomic::Ordering::Relaxed);
            },
            &|| false,
            |f| {
                actual.push((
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
            },
        )
        .expect("fast_blf open");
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
