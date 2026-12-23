//! ASAM MDF 4.x（`.mf4` / `.mdf` v4.00–4.20）纯 Rust 多核解析与流式解码引擎。
//!
//! 严格遵循 ASAM MDF 4.10 / 4.20 规范，零额外三方依赖（复用 `flate2` / `chrono`），支持：
//! * `IDBLOCK`（64 B）：识别 `"MDF     "` / `"UnFinMF "` 且版本号 ≥ 400；
//! * `##HD`：纳秒级启动时间戳 `start_time_ns` + `tz_offset_min` / `dst_offset_min` / `time_flags`；
//! * `##DG` / `##CG` / `##CN`：已排序（`rec_id_size = 0`）与未排序（`rec_id_size = 1/2/4/8`）数据组、
//!   显式时间主通道（`cn_type = 2`）与虚拟时间主通道（`cn_type = 3`，无磁盘时间列按周期合成）、
//!   虚拟数据通道（`cn_type = 6`）、失效位（`inval_bytes` + `inval_bit_pos` + `flags`）；
//! * 数据块：`##DT`（未压缩）、`##DZ`（Deflate / Transposition + Deflate 压缩块）、`##DL`（分块链表）
//!   与 `##HL`（压缩头链表），支持跨块截断记录无缝拼接与分批流式解码；
//! * `##CC`：1:1、线性、有理函数、查表插值/阶梯、区间查表（type 6）、枚举文本映射（type 7，保留数值并提取枚举标签）；
//! * `##TX` / `##MD`：UTF-8 文本及 XML `<TX>...</TX>` 注释/单位提取。

use std::collections::{BTreeMap, HashMap, HashSet};
use std::fs::File;
use std::io::{Read, Seek, SeekFrom};
use std::path::Path;
use std::sync::atomic::{AtomicBool, Ordering};

use chrono::{DateTime, Datelike, Timelike, Utc};
use flate2::read::ZlibDecoder;

use crate::decoder::WallClock;
use crate::error::CoreError;
use crate::mdf3::{
    decode_mdf_channel, fallback_file_metadata_time, Endian, Mdf3File, MdfChannel,
    MdfChannelGroup, MdfConversion, MdfDataChunk, MdfDataType, StartTimeSource,
};

/// 流式读取 `##DT` 原始分块的单次 I/O 缓冲大小（4 MiB）。
const DT_CHUNK_BYTES: usize = 4 * 1024 * 1024;

/// 单个 `##DZ` 块解压后的安全上限（256 MiB），防畸形文件 OOM。
const MAX_DZ_UNCOMPRESSED_BYTES: usize = 256 * 1024 * 1024;

/// 判断 64 字节 `IDBLOCK` 是否为 ASAM MDF 4.x（版本号 400..=499）。
///
/// 路由只看文件头，不看 `.mdf` / `.mf4` / `.dat` 扩展名。版本号必须严格落在
/// 4.xx；不能只写 `>= 400`：大端 MDF 3.30 的版本字段按小端读成 18945，会被
/// 误判成 MDF 4 而送进 4.x 解析器。
#[inline]
pub fn is_mdf4_header(id_buf: &[u8; 64]) -> bool {
    let magic_ok = &id_buf[0..8] == b"MDF     " || &id_buf[0..8] == b"UnFinMF ";
    if !magic_ok {
        return false;
    }
    let version_num = u16::from_le_bytes([id_buf[28], id_buf[29]]);
    (400..500).contains(&version_num)
}

#[derive(Debug)]
struct Mdf4Block {
    id: [u8; 4],
    links: Vec<u64>,
    data_offset: u64,
    data_len: u64,
}

fn read_block_header(
    file: &mut File,
    offset: u64,
    file_size: u64,
) -> Result<Mdf4Block, CoreError> {
    if offset == 0 || offset + 24 > file_size {
        return Err(CoreError::blf_parse(format!(
            "MDF4 块偏移越界：offset={offset}, file_size={file_size}"
        )));
    }
    file.seek(SeekFrom::Start(offset))
        .map_err(|e| CoreError::blf_open(format!("MDF4 定位失败：{e}")))?;
    let mut hdr = [0u8; 24];
    file.read_exact(&mut hdr)
        .map_err(|e| CoreError::blf_parse(format!("MDF4 块头读取失败：{e}")))?;
    let id = [hdr[0], hdr[1], hdr[2], hdr[3]];
    let length = u64::from_le_bytes(hdr[8..16].try_into().unwrap());
    let link_count = u64::from_le_bytes(hdr[16..24].try_into().unwrap());
    if length < 24 || offset.saturating_add(length) > file_size {
        return Err(CoreError::blf_parse(format!(
            "MDF4 块长度非法：id={:?} length={length} offset={offset} file_size={file_size}",
            String::from_utf8_lossy(&id)
        )));
    }
    let links_bytes = link_count
        .checked_mul(8)
        .ok_or_else(|| CoreError::blf_parse("MDF4 链接数溢出".to_string()))?;
    if 24u64.saturating_add(links_bytes) > length {
        return Err(CoreError::blf_parse(format!(
            "MDF4 链接区超出块大小：id={:?} link_count={link_count} length={length}",
            String::from_utf8_lossy(&id)
        )));
    }
    if link_count > 1_000_000 {
        return Err(CoreError::blf_parse(format!(
            "MDF4 链接数异常：{link_count}"
        )));
    }
    let mut link_buf = vec![0u8; links_bytes as usize];
    if !link_buf.is_empty() {
        file.read_exact(&mut link_buf)
            .map_err(|e| CoreError::blf_parse(format!("MDF4 链接表读取失败：{e}")))?;
    }
    let mut links = Vec::with_capacity(link_count as usize);
    for chunk in link_buf.chunks_exact(8) {
        links.push(u64::from_le_bytes(chunk.try_into().unwrap()));
    }
    let data_offset = offset + 24 + links_bytes;
    let data_len = length - 24 - links_bytes;
    Ok(Mdf4Block {
        id,
        links,
        data_offset,
        data_len,
    })
}

fn read_block_data(
    file: &mut File,
    blk: &Mdf4Block,
    max_bytes: usize,
) -> Result<Vec<u8>, CoreError> {
    let take = (blk.data_len as usize).min(max_bytes);
    file.seek(SeekFrom::Start(blk.data_offset))
        .map_err(|e| CoreError::blf_open(format!("MDF4 块体定位失败：{e}")))?;
    let mut buf = vec![0u8; take];
    if take > 0 {
        file.read_exact(&mut buf)
            .map_err(|e| CoreError::blf_parse(format!("MDF4 块体读取失败：{e}")))?;
    }
    Ok(buf)
}

#[inline]
fn le_u16(b: &[u8], off: usize) -> u16 {
    if off + 2 > b.len() {
        0
    } else {
        u16::from_le_bytes([b[off], b[off + 1]])
    }
}

#[inline]
fn le_i16(b: &[u8], off: usize) -> i16 {
    le_u16(b, off) as i16
}

#[inline]
fn le_u32(b: &[u8], off: usize) -> u32 {
    if off + 4 > b.len() {
        0
    } else {
        u32::from_le_bytes([b[off], b[off + 1], b[off + 2], b[off + 3]])
    }
}

#[inline]
fn le_u64(b: &[u8], off: usize) -> u64 {
    if off + 8 > b.len() {
        0
    } else {
        u64::from_le_bytes([
            b[off],
            b[off + 1],
            b[off + 2],
            b[off + 3],
            b[off + 4],
            b[off + 5],
            b[off + 6],
            b[off + 7],
        ])
    }
}

#[inline]
fn le_f64(b: &[u8], off: usize) -> f64 {
    if off + 8 > b.len() {
        0.0
    } else {
        f64::from_le_bytes([
            b[off],
            b[off + 1],
            b[off + 2],
            b[off + 3],
            b[off + 4],
            b[off + 5],
            b[off + 6],
            b[off + 7],
        ])
    }
}

fn read_tx_or_md_text(
    file: &mut File,
    offset: u64,
    file_size: u64,
) -> Option<String> {
    if offset == 0 || offset + 24 > file_size {
        return None;
    }
    let blk = read_block_header(file, offset, file_size).ok()?;
    if &blk.id != b"##TX" && &blk.id != b"##MD" {
        return None;
    }
    let raw = read_block_data(file, &blk, 256 * 1024).ok()?;
    let end = raw.iter().position(|&b| b == 0).unwrap_or(raw.len());
    let s = String::from_utf8_lossy(&raw[..end]).trim().to_string();
    if s.is_empty() {
        return None;
    }
    if &blk.id == b"##MD" {
        extract_md_tx_text(&s)
    } else {
        Some(s)
    }
}

fn extract_md_tx_text(xml: &str) -> Option<String> {
    // 提取 `<TX>...</TX>` 或 `<tx>...</tx>` 主文本；无标签时回退去空白原文
    let lower = xml.to_ascii_lowercase();
    if let Some(start_tag) = lower.find("<tx>") {
        let content_start = start_tag + 4;
        if let Some(rel_end) = lower[content_start..].find("</tx>") {
            let inner = xml[content_start..content_start + rel_end].trim();
            if !inner.is_empty() {
                return Some(unescape_xml_basic(inner));
            }
        }
    }
    // 兼容 `<TX ...>...</TX>` 带属性写法
    if let Some(start_tag) = lower.find("<tx ") {
        if let Some(gt_rel) = lower[start_tag..].find('>') {
            let content_start = start_tag + gt_rel + 1;
            if let Some(rel_end) = lower[content_start..].find("</tx>") {
                let inner = xml[content_start..content_start + rel_end].trim();
                if !inner.is_empty() {
                    return Some(unescape_xml_basic(inner));
                }
            }
        }
    }
    if xml.trim_start().starts_with('<') {
        None
    } else {
        Some(xml.trim().to_string())
    }
}

fn unescape_xml_basic(s: &str) -> String {
    s.replace("&lt;", "<")
        .replace("&gt;", ">")
        .replace("&quot;", "\"")
        .replace("&apos;", "'")
        .replace("&amp;", "&")
}

fn parse_hd_start_time(hd_data: &[u8], path: &Path) -> (Option<WallClock>, f64, StartTimeSource) {
    let start_ns = le_u64(hd_data, 0);
    let tz_offset_min = le_i16(hd_data, 8) as i64;
    let dst_offset_min = le_i16(hd_data, 10) as i64;
    let time_flags = hd_data.get(12).copied().unwrap_or(0);

    // 校验 start_ns 是否落在合理年代（1990-01-01 ~ 2100-01-01）
    if start_ns >= 631_152_000_000_000_000u64 && start_ns <= 4_102_444_800_000_000_000u64 {
        let is_local_ns = (time_flags & 0x01) != 0;
        let has_tz_offsets = (time_flags & 0x02) != 0;
        let tz_total_sec = if has_tz_offsets {
            (tz_offset_min + dst_offset_min) * 60
        } else {
            0
        };
        let total_sec = (start_ns / 1_000_000_000) as i64;
        let sub_ns = (start_ns % 1_000_000_000) as u32;
        let sub_ms = (sub_ns / 1_000_000).min(999) as u16;
        let display_sec = if is_local_ns {
            total_sec
        } else {
            total_sec.saturating_add(tz_total_sec)
        };
        if let Some(dt) = DateTime::<Utc>::from_timestamp(display_sec, sub_ns) {
            let wc = WallClock {
                year: dt.year() as u16,
                month: dt.month() as u16,
                day: dt.day() as u16,
                hour: dt.hour() as u16,
                minute: dt.minute() as u16,
                second: dt.second() as u16,
                millis: sub_ms,
            };
            if wc.is_valid() {
                if let Some(ep) = wc.epoch_seconds() {
                    return (Some(wc), ep, StartTimeSource::HdTimestamp);
                }
            }
        }
    }

    let (wc, ep) = fallback_file_metadata_time(path);
    (wc, ep, StartTimeSource::FileMetadata)
}

/// 仅读取 MDF 4.x 文件头与 `##HD` 启动时间（供 `read_mdf3_timing` 快速复用）。
pub fn read_mdf4_header_only(
    path: &Path,
) -> Result<(Option<WallClock>, f64, StartTimeSource), CoreError> {
    let mut file = File::open(path).map_err(|e| {
        CoreError::blf_open(format!("无法打开 MDF4 文件 {}：{e}", path.display()))
    })?;
    let file_size = file
        .metadata()
        .map_err(|e| CoreError::blf_open(format!("读取 MDF4 大小失败：{e}")))?
        .len();
    if file_size < 104 {
        return Err(CoreError::blf_parse(format!(
            "MDF4 文件过小（{file_size} 字节）：{}",
            path.display()
        )));
    }
    let mut id_buf = [0u8; 64];
    file.read_exact(&mut id_buf)
        .map_err(|e| CoreError::blf_parse(format!("读取 MDF4 IDBLOCK 失败：{e}")))?;
    if !is_mdf4_header(&id_buf) {
        return Err(CoreError::blf_parse(format!(
            "文件头不是标准 ASAM MDF 4.x：{}",
            path.display()
        )));
    }
    let hd = read_block_header(&mut file, 64, file_size)?;
    if &hd.id != b"##HD" {
        return Err(CoreError::blf_parse("MDF4 ##HD 头块标识无效".to_string()));
    }
    let hd_data = read_block_data(&mut file, &hd, 128)?;
    Ok(parse_hd_start_time(&hd_data, path))
}

fn collect_data_chunks(
    file: &mut File,
    offset: u64,
    file_size: u64,
    visited: &mut HashSet<u64>,
    out: &mut Vec<MdfDataChunk>,
) -> Result<(), CoreError> {
    if offset == 0 || !visited.insert(offset) {
        return Ok(());
    }
    let blk = read_block_header(file, offset, file_size)?;
    match &blk.id {
        b"##DT" => {
            if blk.data_len > 0 {
                out.push(MdfDataChunk::Raw {
                    offset: blk.data_offset,
                    len: blk.data_len,
                });
            }
        }
        b"##DZ" => {
            if blk.data_len < 24 {
                return Ok(());
            }
            let dz_hdr = read_block_data(file, &blk, 24)?;
            let org_type = [dz_hdr[0], dz_hdr[1]];
            if &org_type != b"DT" {
                return Ok(());
            }
            let zip_type = dz_hdr[2];
            let zip_param = le_u32(&dz_hdr, 4);
            let org_len = le_u64(&dz_hdr, 8);
            let comp_len = le_u64(&dz_hdr, 16);
            let comp_offset = blk.data_offset + 24;
            let avail = blk.data_len.saturating_sub(24);
            let eff_comp = comp_len.min(avail);
            if org_len > 0 && eff_comp > 0 {
                out.push(MdfDataChunk::Deflate {
                    offset: comp_offset,
                    comp_len: eff_comp,
                    org_len,
                    zip_type,
                    zip_param,
                });
            }
        }
        b"##HL" => {
            if let Some(&dl_first) = blk.links.first() {
                collect_data_chunks(file, dl_first, file_size, visited, out)?;
            }
        }
        b"##DL" => {
            // links[0] = dl_next, links[1..] = data block links (##DT / ##DZ)
            for &child in blk.links.iter().skip(1) {
                if child != 0 {
                    collect_data_chunks(file, child, file_size, visited, out)?;
                }
            }
            if let Some(&dl_next) = blk.links.first() {
                if dl_next != 0 {
                    collect_data_chunks(file, dl_next, file_size, visited, out)?;
                }
            }
        }
        _ => {}
    }
    Ok(())
}

fn parse_cc4_block(
    file: &mut File,
    offset: u64,
    file_size: u64,
) -> (MdfConversion, Option<String>, BTreeMap<i64, String>) {
    if offset == 0 || offset + 24 > file_size {
        return (MdfConversion::Identity, None, BTreeMap::new());
    }
    let Ok(blk) = read_block_header(file, offset, file_size) else {
        return (MdfConversion::Identity, None, BTreeMap::new());
    };
    if &blk.id != b"##CC" {
        return (MdfConversion::Identity, None, BTreeMap::new());
    }
    let cc_unit = blk
        .links
        .get(1)
        .copied()
        .and_then(|u_off| read_tx_or_md_text(file, u_off, file_size));
    let Ok(data) = read_block_data(file, &blk, 256 * 1024) else {
        return (MdfConversion::Identity, cc_unit, BTreeMap::new());
    };
    if data.len() < 24 {
        return (MdfConversion::Identity, cc_unit, BTreeMap::new());
    }
    let cc_type = data[0];
    let val_count = le_u16(&data, 6) as usize;
    let mut vals: Vec<f64> = Vec::with_capacity(val_count.min(4096));
    let val_base = 24usize;
    for i in 0..val_count {
        let off = val_base + i * 8;
        if off + 8 > data.len() {
            break;
        }
        vals.push(le_f64(&data, off));
    }
    let mut enums = BTreeMap::new();
    let conv = match cc_type {
        0 => MdfConversion::Identity,
        1 if vals.len() >= 2 => MdfConversion::Linear {
            offset: vals[0],
            factor: vals[1],
        },
        2 if vals.len() >= 6 => MdfConversion::Rational([
            vals[0], vals[1], vals[2], vals[3], vals[4], vals[5],
        ]),
        4 | 5 => {
            let n = vals.len() / 2;
            let mut pairs = Vec::with_capacity(n);
            for i in 0..n {
                pairs.push((vals[2 * i], vals[2 * i + 1]));
            }
            pairs.sort_by(|a, b| a.0.total_cmp(&b.0));
            MdfConversion::Tabular {
                pairs,
                interpolate: cc_type == 4,
            }
        }
        6 if vals.len() >= 4 => {
            // 3*n + 1: (key_min_i, key_max_i, val_i)..., default_val
            let n = (vals.len() - 1) / 3;
            let mut ranges = Vec::with_capacity(n);
            for i in 0..n {
                ranges.push((vals[3 * i], vals[3 * i + 1], vals[3 * i + 2]));
            }
            let default = vals[3 * n];
            MdfConversion::RangeTabular { ranges, default }
        }
        7 => {
            // 值到文本枚举：cc_ref 链接从 links[4] 开始，前 val_count 个对应每个键的 ##TX
            let ref_links = if blk.links.len() > 4 {
                &blk.links[4..]
            } else {
                &[]
            };
            for (i, &k) in vals.iter().enumerate() {
                if k.is_finite() && (k - k.round()).abs() < 1e-9 {
                    if let Some(&tx_off) = ref_links.get(i) {
                        if let Some(txt) = read_tx_or_md_text(file, tx_off, file_size) {
                            enums.insert(k.round() as i64, txt);
                        }
                    }
                }
            }
            MdfConversion::Identity
        }
        _ => MdfConversion::Identity,
    };
    (conv, cc_unit, enums)
}

fn read_si_name(file: &mut File, offset: u64, file_size: u64) -> Option<String> {
    if offset == 0 || offset + 24 > file_size {
        return None;
    }
    let blk = read_block_header(file, offset, file_size).ok()?;
    if &blk.id != b"##SI" {
        return None;
    }
    // links[0] = tx_name, links[1] = tx_path
    blk.links
        .first()
        .copied()
        .and_then(|o| read_tx_or_md_text(file, o, file_size))
        .or_else(|| {
            blk.links
                .get(1)
                .copied()
                .and_then(|o| read_tx_or_md_text(file, o, file_size))
        })
}

fn map_mdf4_data_type(dt: u8, bit_count: u32) -> Option<MdfDataType> {
    match dt {
        0 => Some(MdfDataType::Unsigned(Endian::Little)),
        1 => Some(MdfDataType::Unsigned(Endian::Big)),
        2 => Some(MdfDataType::Signed(Endian::Little)),
        3 => Some(MdfDataType::Signed(Endian::Big)),
        4 => {
            if bit_count == 32 {
                Some(MdfDataType::Float32(Endian::Little))
            } else if bit_count == 64 {
                Some(MdfDataType::Float64(Endian::Little))
            } else {
                None
            }
        }
        5 => {
            if bit_count == 32 {
                Some(MdfDataType::Float32(Endian::Big))
            } else if bit_count == 64 {
                Some(MdfDataType::Float64(Endian::Big))
            } else {
                None
            }
        }
        _ => None, // 字符串 / 字节数组 / CANopen 日期等非标量数值通道跳过
    }
}

/// 打开并解析 ASAM MDF 4.x 全部元数据块，返回统一的 `Mdf3File` 结构。
pub fn open_mdf4(path: &Path) -> Result<Mdf3File, CoreError> {
    let mut file = File::open(path).map_err(|e| {
        CoreError::blf_open(format!("无法打开 MDF4 文件 {}：{e}", path.display()))
    })?;
    let file_size = file
        .metadata()
        .map_err(|e| CoreError::blf_open(format!("读取 MDF4 大小失败：{e}")))?
        .len();
    if file_size < 104 {
        return Err(CoreError::blf_parse(format!(
            "MDF4 文件过小（{file_size} 字节）：{}",
            path.display()
        )));
    }
    let mut id_buf = [0u8; 64];
    file.read_exact(&mut id_buf)
        .map_err(|e| CoreError::blf_parse(format!("读取 MDF4 IDBLOCK 失败：{e}")))?;
    if !is_mdf4_header(&id_buf) {
        return Err(CoreError::blf_parse(format!(
            "文件头不是标准 ASAM MDF 4.x：{}",
            path.display()
        )));
    }
    let version_num = le_u16(&id_buf, 28);
    let prog_raw = &id_buf[16..24];
    let prog_end = prog_raw.iter().position(|&b| b == 0).unwrap_or(prog_raw.len());
    let program_id = String::from_utf8_lossy(&prog_raw[..prog_end])
        .trim()
        .to_string();

    let hd = read_block_header(&mut file, 64, file_size)?;
    if &hd.id != b"##HD" {
        return Err(CoreError::blf_parse("MDF4 ##HD 头块标识无效".to_string()));
    }
    let hd_data = read_block_data(&mut file, &hd, 128)?;
    let (start_wall, start_epoch, start_source) = parse_hd_start_time(&hd_data, path);

    let mut groups: Vec<MdfChannelGroup> = Vec::new();
    let mut used_group_names: HashSet<String> = HashSet::new();
    let mut visited_dg: HashSet<u64> = HashSet::new();
    let mut dg_off = hd.links.first().copied().unwrap_or(0);
    let mut dg_idx = 0usize;

    while dg_off != 0 && visited_dg.insert(dg_off) {
        let dg = read_block_header(&mut file, dg_off, file_size)?;
        if &dg.id != b"##DG" {
            break;
        }
        let dg_next = dg.links.first().copied().unwrap_or(0);
        let cg_first = dg.links.get(1).copied().unwrap_or(0);
        let data_link = dg.links.get(2).copied().unwrap_or(0);
        let dg_data = read_block_data(&mut file, &dg, 16)?;
        let rec_id_size = dg_data.first().copied().unwrap_or(0);

        let mut chunks: Vec<MdfDataChunk> = Vec::new();
        if data_link != 0 {
            let mut visited_data = HashSet::new();
            collect_data_chunks(&mut file, data_link, file_size, &mut visited_data, &mut chunks)?;
        }

        let mut visited_cg: HashSet<u64> = HashSet::new();
        let mut cg_off = cg_first;
        let mut cg_idx = 0usize;

        while cg_off != 0 && visited_cg.insert(cg_off) {
            let cg = read_block_header(&mut file, cg_off, file_size)?;
            if &cg.id != b"##CG" {
                break;
            }
            let cg_next = cg.links.first().copied().unwrap_or(0);
            let cn_first = cg.links.get(1).copied().unwrap_or(0);
            let tx_acq_name = cg.links.get(2).copied().unwrap_or(0);
            let si_acq_source = cg.links.get(3).copied().unwrap_or(0);
            let md_cg_comment = cg.links.get(5).copied().unwrap_or(0);

            let cg_data = read_block_data(&mut file, &cg, 64)?;
            if cg_data.len() < 32 {
                cg_off = cg_next;
                cg_idx += 1;
                continue;
            }
            let record_id_u64 = le_u64(&cg_data, 0);
            let cycle_count = le_u64(&cg_data, 8);
            let cg_flags = le_u16(&cg_data, 16);
            let data_bytes = le_u32(&cg_data, 24) as usize;
            let inval_bytes = le_u32(&cg_data, 28) as usize;

            // 跳过 VLSD（变长字符串/字节数组）通道组
            if (cg_flags & 0x01) != 0 {
                cg_off = cg_next;
                cg_idx += 1;
                continue;
            }

            let raw_group_label = read_tx_or_md_text(&mut file, tx_acq_name, file_size)
                .or_else(|| read_si_name(&mut file, si_acq_source, file_size))
                .or_else(|| read_tx_or_md_text(&mut file, md_cg_comment, file_size))
                .unwrap_or_default();

            let mut time_channel: Option<MdfChannel> = None;
            let mut channels: Vec<MdfChannel> = Vec::new();
            let mut seen_ch_names: HashSet<String> = HashSet::new();
            let mut visited_cn: HashSet<u64> = HashSet::new();
            let mut cn_off = cn_first;

            while cn_off != 0 && visited_cn.insert(cn_off) {
                let cn = read_block_header(&mut file, cn_off, file_size)?;
                if &cn.id != b"##CN" {
                    break;
                }
                let cn_next = cn.links.first().copied().unwrap_or(0);
                let tx_name = cn.links.get(2).copied().unwrap_or(0);
                let cc_link = cn.links.get(4).copied().unwrap_or(0);
                let md_unit = cn.links.get(6).copied().unwrap_or(0);
                let md_comment = cn.links.get(7).copied().unwrap_or(0);

                let cn_data = read_block_data(&mut file, &cn, 128)?;
                if cn_data.len() < 24 {
                    cn_off = cn_next;
                    continue;
                }
                let cn_type = cn_data[0];
                let sync_type = cn_data[1];
                let raw_dt = cn_data[2];
                let bit_offset_u8 = cn_data[3] as usize;
                let byte_offset = le_u32(&cn_data, 4) as usize;
                let bit_count = le_u32(&cn_data, 8);
                let cn_flags = le_u32(&cn_data, 12);
                let inval_bit_pos_raw = le_u32(&cn_data, 16);
                let val_range_valid = (cn_flags & 0x08) != 0 && cn_data.len() >= 40;
                let val_min = if val_range_valid {
                    Some(le_f64(&cn_data, 24)).filter(|v| v.is_finite())
                } else {
                    None
                };
                let val_max = if val_range_valid {
                    Some(le_f64(&cn_data, 32)).filter(|v| v.is_finite())
                } else {
                    None
                };

                let all_invalid = (cn_flags & 0x01) != 0;
                let inval_bit_pos = if (cn_flags & 0x02) != 0 && inval_bytes > 0 {
                    Some(inval_bit_pos_raw)
                } else {
                    None
                };

                let is_master_time = (cn_type == 2 || cn_type == 3) && (sync_type == 1 || sync_type == 0);
                let is_virtual = cn_type == 3 || cn_type == 6;

                let data_type = if is_virtual {
                    Some(MdfDataType::Float64(Endian::Little))
                } else {
                    map_mdf4_data_type(raw_dt, bit_count)
                };

                let Some(data_type) = data_type else {
                    cn_off = cn_next;
                    continue;
                };

                // 非虚拟通道必须具备有效位宽
                if !is_virtual && (bit_count == 0 || bit_count > 64) {
                    cn_off = cn_next;
                    continue;
                }

                // 仅支持固定长度数据通道（0）、主时间通道（2/3）与虚拟数据通道（6）
                if !matches!(cn_type, 0 | 2 | 3 | 6) {
                    cn_off = cn_next;
                    continue;
                }

                let (conversion, cc_unit, enum_values) =
                    parse_cc4_block(&mut file, cc_link, file_size);
                let unit = read_tx_or_md_text(&mut file, md_unit, file_size)
                    .or(cc_unit)
                    .unwrap_or_default();
                let description = read_tx_or_md_text(&mut file, md_comment, file_size)
                    .unwrap_or_default();
                let raw_name = read_tx_or_md_text(&mut file, tx_name, file_size)
                    .unwrap_or_else(|| format!("Ch_{}_{}", dg_idx, channels.len()));
                let sanitized = sanitize_name(&raw_name);

                let mdf_ch = MdfChannel {
                    name: sanitized.clone(),
                    unit,
                    description,
                    is_time: is_master_time,
                    bit_offset: byte_offset.saturating_mul(8).saturating_add(bit_offset_u8),
                    num_bits: bit_count.min(64) as u16,
                    data_type,
                    conversion,
                    min: val_min,
                    max: val_max,
                    sampling_rate_s: None,
                    is_virtual_master: is_virtual,
                    inval_bit_pos,
                    all_invalid,
                    enum_values,
                };

                if is_master_time && time_channel.is_none() {
                    time_channel = Some(mdf_ch);
                } else if !is_master_time {
                    let mut final_name = sanitized;
                    if !seen_ch_names.insert(final_name.clone()) {
                        let mut suffix = 2usize;
                        loop {
                            let cand = format!("{final_name}_{suffix}");
                            if seen_ch_names.insert(cand.clone()) {
                                final_name = cand;
                                break;
                            }
                            suffix += 1;
                        }
                    }
                    let mut ch_owned = mdf_ch;
                    ch_owned.name = final_name;
                    channels.push(ch_owned);
                }

                cn_off = cn_next;
            }

            if !channels.is_empty() {
                let cycle_ms = estimate_mdf4_cycle_ms(
                    &mut file,
                    &chunks,
                    rec_id_size,
                    data_bytes + inval_bytes,
                    cycle_count,
                    time_channel.as_ref(),
                );
                let base_name = if !raw_group_label.is_empty() {
                    sanitize_name(&raw_group_label)
                } else if let Some(ms) = cycle_ms {
                    format_rate_group_name(ms)
                } else {
                    format!("Group_{}", groups.len() + 1)
                };
                let mut group_name = base_name;
                if !used_group_names.insert(group_name.clone()) {
                    let mut n = 2usize;
                    loop {
                        let cand = format!("{group_name}_{n}");
                        if used_group_names.insert(cand.clone()) {
                            group_name = cand;
                            break;
                        }
                        n += 1;
                    }
                }
                let first_data_off = chunks
                    .first()
                    .map(|c| match c {
                        MdfDataChunk::Raw { offset, .. } => *offset,
                        MdfDataChunk::Deflate { offset, .. } => *offset,
                    })
                    .unwrap_or(0);
                groups.push(MdfChannelGroup {
                    dg_index: dg_idx,
                    cg_index: cg_idx,
                    group_name,
                    data_offset: first_data_off,
                    num_record_ids: if rec_id_size > 0 { 1 } else { 0 },
                    record_id: record_id_u64 as u16,
                    record_size: data_bytes,
                    num_records: cycle_count,
                    time_channel,
                    channels,
                    cycle_ms,
                    rec_id_size,
                    inval_bytes,
                    record_id_u64,
                    data_chunks: chunks.clone(),
                });
            }

            cg_off = cg_next;
            cg_idx += 1;
        }

        dg_off = dg_next;
        dg_idx += 1;
    }

    Ok(Mdf3File {
        path: path.to_path_buf(),
        file_size,
        version_num,
        program_id,
        default_endian: Endian::Little,
        code_page: 65001,
        start_wall,
        start_epoch,
        start_source,
        groups,
    })
}

fn sanitize_name(raw: &str) -> String {
    let trimmed = raw.trim();
    if trimmed.is_empty() {
        return "Signal".to_string();
    }
    trimmed
        .chars()
        .map(|c| if c == '/' || c == '\r' || c == '\n' { '_' } else { c })
        .collect()
}

fn format_rate_group_name(ms: f64) -> String {
    if ms >= 1.0 && (ms - ms.round()).abs() < 0.05 {
        format!("Group_{}ms", ms.round() as u64)
    } else if ms >= 0.01 {
        format!("Group_{ms:.2}ms")
    } else {
        "Group_Fast".to_string()
    }
}

/// 解压单个 `##DZ` 块（支持 `zip_type = 0` 纯 Deflate 与 `zip_type = 1` 转置 + Deflate）。
fn decompress_dz_chunk(
    file: &mut File,
    offset: u64,
    comp_len: u64,
    org_len: u64,
    zip_type: u8,
    zip_param: u32,
) -> Result<Vec<u8>, CoreError> {
    if org_len as usize > MAX_DZ_UNCOMPRESSED_BYTES {
        return Err(CoreError::blf_parse(format!(
            "MDF4 DZ 块解压大小超出安全上限：{org_len} 字节"
        )));
    }
    file.seek(SeekFrom::Start(offset))
        .map_err(|e| CoreError::blf_open(format!("MDF4 DZ 块定位失败：{e}")))?;
    let mut comp = vec![0u8; comp_len as usize];
    file.read_exact(&mut comp)
        .map_err(|e| CoreError::blf_parse(format!("MDF4 DZ 压缩数据读取失败：{e}")))?;
    let mut decoder = ZlibDecoder::new(&comp[..]);
    let mut raw = Vec::with_capacity(org_len as usize);
    decoder
        .read_to_end(&mut raw)
        .map_err(|e| CoreError::blf_parse(format!("MDF4 DZ zlib 解压失败：{e}")))?;
    if zip_type == 1 && zip_param > 1 {
        Ok(untranspose_dz(&raw, zip_param as usize))
    } else {
        Ok(raw)
    }
}

/// ASAM MDF 4.10 §4.22 转置逆变换：按列宽 `cols = zip_parameter` 还原逐行记录布局。
pub(crate) fn untranspose_dz(transposed: &[u8], cols: usize) -> Vec<u8> {
    let total = transposed.len();
    if cols <= 1 || total < cols {
        return transposed.to_vec();
    }
    let rows = total / cols;
    let rem = total % cols;
    let mut out = vec![0u8; total];
    for c in 0..cols {
        let col_slice = &transposed[c * rows..(c + 1) * rows];
        for r in 0..rows {
            out[r * cols + c] = col_slice[r];
        }
    }
    if rem > 0 {
        let tail_start = rows * cols;
        out[tail_start..].copy_from_slice(&transposed[tail_start..]);
    }
    out
}

/// 跨 `##DT` / `##DZ` / `##DL` 分块的流式字节读取器，无缝处理跨块记录边界。
struct ChunkByteReader<'a> {
    file: &'a mut File,
    chunks: &'a [MdfDataChunk],
    chunk_idx: usize,
    raw_rem: u64,
    raw_pos: u64,
    mem_buf: Vec<u8>,
    mem_pos: usize,
}

impl<'a> ChunkByteReader<'a> {
    fn new(file: &'a mut File, chunks: &'a [MdfDataChunk]) -> Self {
        Self {
            file,
            chunks,
            chunk_idx: 0,
            raw_rem: 0,
            raw_pos: 0,
            mem_buf: Vec::new(),
            mem_pos: 0,
        }
    }

    fn read_exact_or_eof(&mut self, dst: &mut [u8], on_bytes: &dyn Fn(u64)) -> Result<usize, CoreError> {
        let mut filled = 0usize;
        while filled < dst.len() {
            if self.mem_pos < self.mem_buf.len() {
                let avail = self.mem_buf.len() - self.mem_pos;
                let take = avail.min(dst.len() - filled);
                dst[filled..filled + take]
                    .copy_from_slice(&self.mem_buf[self.mem_pos..self.mem_pos + take]);
                self.mem_pos += take;
                filled += take;
                continue;
            }
            if self.raw_rem > 0 {
                let want = (dst.len() - filled).min(self.raw_rem as usize);
                self.file
                    .seek(SeekFrom::Start(self.raw_pos))
                    .map_err(|e| CoreError::blf_open(format!("MDF4 DT 定位失败：{e}")))?;
                let n = self
                    .file
                    .read(&mut dst[filled..filled + want])
                    .map_err(|e| CoreError::blf_parse(format!("MDF4 DT 读取失败：{e}")))?;
                if n == 0 {
                    self.raw_rem = 0;
                    break;
                }
                self.raw_pos += n as u64;
                self.raw_rem -= n as u64;
                on_bytes(n as u64);
                filled += n;
                continue;
            }
            if self.chunk_idx >= self.chunks.len() {
                break;
            }
            let chunk = self.chunks[self.chunk_idx].clone();
            self.chunk_idx += 1;
            match chunk {
                MdfDataChunk::Raw { offset, len } => {
                    self.raw_pos = offset;
                    self.raw_rem = len;
                }
                MdfDataChunk::Deflate {
                    offset,
                    comp_len,
                    org_len,
                    zip_type,
                    zip_param,
                } => {
                    self.mem_buf = decompress_dz_chunk(
                        self.file, offset, comp_len, org_len, zip_type, zip_param,
                    )?;
                    self.mem_pos = 0;
                    on_bytes(comp_len);
                }
            }
        }
        Ok(filled)
    }
}

fn estimate_mdf4_cycle_ms(
    file: &mut File,
    chunks: &[MdfDataChunk],
    rec_id_size: u8,
    stride: usize,
    num_records: u64,
    time_ch: Option<&MdfChannel>,
) -> Option<f64> {
    let tc = time_ch?;
    if tc.is_virtual_master {
        let t0 = tc.conversion.apply(0.0);
        let t1 = tc.conversion.apply(1.0);
        let dt = t1 - t0;
        if dt.is_finite() && dt > 0.0 {
            return Some(dt * 1000.0);
        }
        return None;
    }
    if rec_id_size != 0 || stride == 0 || num_records < 2 || chunks.is_empty() {
        return None;
    }
    let probe = (num_records as usize).min(64);
    let need = probe.checked_mul(stride)?;
    let mut reader = ChunkByteReader::new(file, chunks);
    let mut buf = vec![0u8; need];
    let got = reader.read_exact_or_eof(&mut buf, &|_| {}).ok()?;
    let actual = got / stride;
    if actual < 2 {
        return None;
    }
    let mut deltas = Vec::with_capacity(actual - 1);
    let mut prev: Option<f64> = None;
    for i in 0..actual {
        let rec = &buf[i * stride..(i + 1) * stride];
        if let Some(t) = decode_mdf_channel(rec, tc) {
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

#[inline]
fn decode_mdf4_value(rec: &[u8], data_bytes: usize, ch: &MdfChannel, rec_idx: u64) -> Option<f64> {
    if ch.all_invalid {
        return None;
    }
    if let Some(bit_pos) = ch.inval_bit_pos {
        let byte_idx = data_bytes + (bit_pos as usize / 8);
        let bit_idx = bit_pos as usize % 8;
        if let Some(&b) = rec.get(byte_idx) {
            if (b & (1u8 << bit_idx)) != 0 {
                return None;
            }
        }
    }
    if ch.is_virtual_master {
        let v = ch.conversion.apply(rec_idx as f64);
        return if v.is_finite() { Some(v) } else { None };
    }
    decode_mdf_channel(&rec[..data_bytes.min(rec.len())], ch)
}

#[inline]
fn decode_record_id_le(buf: &[u8]) -> u64 {
    match buf.len() {
        1 => buf[0] as u64,
        2 => u16::from_le_bytes([buf[0], buf[1]]) as u64,
        4 => u32::from_le_bytes([buf[0], buf[1], buf[2], buf[3]]) as u64,
        8 => u64::from_le_bytes([
            buf[0], buf[1], buf[2], buf[3], buf[4], buf[5], buf[6], buf[7],
        ]),
        _ => 0,
    }
}

/// 按批流式解码单个 MDF 4.x 通道组中选定的通道（兼容 DT/DZ/DL/HL、已排序与未排序、虚拟主时间与失效位）。
pub fn stream_mdf4_group_signals<F, B>(
    mdf: &Mdf3File,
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
    let stride = group.record_size.saturating_add(group.inval_bytes);
    if selected_indices.is_empty() || group.num_records == 0 {
        return Ok(0);
    }
    // 允许全虚拟通道（stride == 0）但一般需要有效数据块
    if stride > 0 && group.data_chunks.is_empty() {
        return Ok(0);
    }
    let selected_channels: Vec<&MdfChannel> = selected_indices
        .iter()
        .filter_map(|&idx| group.channels.get(idx))
        .collect();
    if selected_channels.is_empty() {
        return Ok(0);
    }

    let mut file = File::open(&mdf.path).map_err(|e| {
        CoreError::blf_open(format!("无法读取 MDF4 文件 {}：{e}", mdf.path.display()))
    })?;
    let fallback_dt = group
        .cycle_ms
        .map(|ms| ms / 1000.0)
        .filter(|dt| dt.is_finite() && *dt > 0.0)
        .unwrap_or(0.01);

    let mut total_emitted = 0u64;
    let mut reader = ChunkByteReader::new(&mut file, &group.data_chunks);

    if group.rec_id_size == 0 {
        let eff_stride = stride.max(1);
        let recs_per_chunk = (DT_CHUNK_BYTES / eff_stride).max(1).min(65536);
        let mut buf = vec![0u8; recs_per_chunk * stride];
        let mut remaining = group.num_records;
        let mut rec_idx = 0u64;

        while remaining > 0 {
            if cancel.load(Ordering::Relaxed) {
                return Err(CoreError::cancelled("已取消：用户在读取 MDF4 阶段取消了任务"));
            }
            let take = (remaining as usize).min(recs_per_chunk);
            let actual = if stride == 0 {
                take
            } else {
                let want_bytes = take * stride;
                let got = reader.read_exact_or_eof(&mut buf[..want_bytes], on_bytes)?;
                if got < stride {
                    break;
                }
                got / stride
            };
            let mut times = Vec::with_capacity(actual);
            let mut cols: Vec<Vec<Option<f64>>> = (0..selected_channels.len())
                .map(|_| Vec::with_capacity(actual))
                .collect();

            for i in 0..actual {
                let rec = if stride > 0 {
                    &buf[i * stride..(i + 1) * stride]
                } else {
                    &[]
                };
                let t_rel = match group.time_channel.as_ref() {
                    Some(tc) => decode_mdf4_value(rec, group.record_size, tc, rec_idx)
                        .unwrap_or(rec_idx as f64 * fallback_dt),
                    None => rec_idx as f64 * fallback_dt,
                };
                let cur_idx = rec_idx;
                rec_idx += 1;
                if !t_rel.is_finite() {
                    continue;
                }
                times.push(mdf.start_epoch + t_rel);
                for (ci, ch) in selected_channels.iter().enumerate() {
                    cols[ci].push(decode_mdf4_value(rec, group.record_size, ch, cur_idx));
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
        // 未排序数据块：同一 DG 下多个 CG 按 rec_id_size（1/2/4/8 字节）混排
        let id_len = group.rec_id_size as usize;
        if !matches!(id_len, 1 | 2 | 4 | 8) {
            return Err(CoreError::blf_parse(format!(
                "MDF4 不支持的 record_id 字节数：{id_len}"
            )));
        }
        let dg_strides: HashMap<u64, usize> = mdf
            .groups
            .iter()
            .filter(|g| g.dg_index == group.dg_index)
            .map(|g| (g.record_id_u64, g.record_size.saturating_add(g.inval_bytes)))
            .collect();
        let target_id = group.record_id_u64;
        let mut times = Vec::with_capacity(8192);
        let mut cols: Vec<Vec<Option<f64>>> = (0..selected_channels.len())
            .map(|_| Vec::with_capacity(8192))
            .collect();
        let mut seen_target = 0u64;
        let mut id_buf = [0u8; 8];
        let mut scratch = vec![0u8; 4096];

        while seen_target < group.num_records {
            if (seen_target & 0x0FFF) == 0 && cancel.load(Ordering::Relaxed) {
                return Err(CoreError::cancelled("已取消：用户在读取 MDF4 阶段取消了任务"));
            }
            let got_id = reader.read_exact_or_eof(&mut id_buf[..id_len], on_bytes)?;
            if got_id < id_len {
                break;
            }
            let rid = decode_record_id_le(&id_buf[..id_len]);
            let Some(&rstride) = dg_strides.get(&rid) else {
                break;
            };
            if scratch.len() < rstride {
                scratch.resize(rstride, 0);
            }
            if rstride > 0 {
                let got_rec = reader.read_exact_or_eof(&mut scratch[..rstride], on_bytes)?;
                if got_rec < rstride {
                    break;
                }
            }
            if rid == target_id {
                let rec = &scratch[..rstride];
                let t_rel = match group.time_channel.as_ref() {
                    Some(tc) => decode_mdf4_value(rec, group.record_size, tc, seen_target)
                        .unwrap_or(seen_target as f64 * fallback_dt),
                    None => seen_target as f64 * fallback_dt,
                };
                let cur_idx = seen_target;
                seen_target += 1;
                if t_rel.is_finite() {
                    times.push(mdf.start_epoch + t_rel);
                    for (ci, ch) in selected_channels.iter().enumerate() {
                        cols[ci].push(decode_mdf4_value(rec, group.record_size, ch, cur_idx));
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

#[cfg(test)]
mod tests {
    use super::*;
    use flate2::write::ZlibEncoder;
    use flate2::Compression;
    use std::io::Write;
    use tempfile::tempdir;

    struct Mdf4Builder {
        buf: Vec<u8>,
    }

    impl Mdf4Builder {
        fn new() -> Self {
            let mut buf = vec![0u8; 64];
            buf[0..8].copy_from_slice(b"MDF     ");
            buf[8..16].copy_from_slice(b"4.10    ");
            buf[16..24].copy_from_slice(b"FBLFTEST");
            buf[28..30].copy_from_slice(&410u16.to_le_bytes());
            Self { buf }
        }

        fn align8(&mut self) {
            while self.buf.len() % 8 != 0 {
                self.buf.push(0);
            }
        }

        fn add_block(&mut self, id: &[u8; 4], links: &[u64], data: &[u8]) -> u64 {
            self.align8();
            let off = self.buf.len() as u64;
            let len = 24u64 + (links.len() as u64) * 8 + (data.len() as u64);
            self.buf.extend_from_slice(id);
            self.buf.extend_from_slice(&0u32.to_le_bytes());
            self.buf.extend_from_slice(&len.to_le_bytes());
            self.buf.extend_from_slice(&(links.len() as u64).to_le_bytes());
            for &l in links {
                self.buf.extend_from_slice(&l.to_le_bytes());
            }
            self.buf.extend_from_slice(data);
            self.align8();
            off
        }

        fn patch_link(&mut self, block_off: u64, link_idx: usize, target: u64) {
            let pos = block_off as usize + 24 + link_idx * 8;
            self.buf[pos..pos + 8].copy_from_slice(&target.to_le_bytes());
        }

        fn add_tx(&mut self, text: &str) -> u64 {
            let mut d = text.as_bytes().to_vec();
            d.push(0);
            self.add_block(b"##TX", &[], &d)
        }

        fn add_cc_linear(&mut self, offset: f64, factor: f64) -> u64 {
            let mut d = vec![0u8; 24 + 16];
            d[0] = 1; // linear
            d[6..8].copy_from_slice(&2u16.to_le_bytes());
            d[24..32].copy_from_slice(&offset.to_le_bytes());
            d[32..40].copy_from_slice(&factor.to_le_bytes());
            self.add_block(b"##CC", &[0, 0, 0, 0], &d)
        }

        fn add_dz(&mut self, raw: &[u8], zip_type: u8, zip_param: u32) -> u64 {
            let payload = if zip_type == 1 && zip_param > 1 {
                let cols = zip_param as usize;
                let rows = raw.len() / cols;
                let rem = raw.len() % cols;
                let mut t = vec![0u8; raw.len()];
                for c in 0..cols {
                    for r in 0..rows {
                        t[c * rows + r] = raw[r * cols + c];
                    }
                }
                if rem > 0 {
                    let s = rows * cols;
                    t[s..].copy_from_slice(&raw[s..]);
                }
                t
            } else {
                raw.to_vec()
            };
            let mut enc = ZlibEncoder::new(Vec::new(), Compression::default());
            enc.write_all(&payload).unwrap();
            let comp = enc.finish().unwrap();
            let mut d = Vec::with_capacity(24 + comp.len());
            d.extend_from_slice(b"DT");
            d.push(zip_type);
            d.push(0);
            d.extend_from_slice(&zip_param.to_le_bytes());
            d.extend_from_slice(&(raw.len() as u64).to_le_bytes());
            d.extend_from_slice(&(comp.len() as u64).to_le_bytes());
            d.extend_from_slice(&comp);
            self.add_block(b"##DZ", &[], &d)
        }
    }

    fn make_cn_data(
        cn_type: u8,
        sync_type: u8,
        data_type: u8,
        bit_offset: u8,
        byte_offset: u32,
        bit_count: u32,
        flags: u32,
        inval_bit_pos: u32,
    ) -> Vec<u8> {
        let mut d = vec![0u8; 40];
        d[0] = cn_type;
        d[1] = sync_type;
        d[2] = data_type;
        d[3] = bit_offset;
        d[4..8].copy_from_slice(&byte_offset.to_le_bytes());
        d[8..12].copy_from_slice(&bit_count.to_le_bytes());
        d[12..16].copy_from_slice(&flags.to_le_bytes());
        d[16..20].copy_from_slice(&inval_bit_pos.to_le_bytes());
        d
    }

    #[test]
    fn mdf4_dz_transposed_hl_dl_virtual_time_and_invalidation() {
        let dir = tempdir().unwrap();
        let path = dir.path().join("sample.mf4");
        let mut b = Mdf4Builder::new();

        // ##HD at offset 64: 2026-06-15 12:00:00 UTC = 1781524800s
        let mut hd_data = vec![0u8; 32];
        let start_ns: u64 = 1_781_524_800u64 * 1_000_000_000;
        hd_data[0..8].copy_from_slice(&start_ns.to_le_bytes());
        hd_data[8..10].copy_from_slice(&480i16.to_le_bytes()); // UTC+8
        hd_data[12] = 0x02; // tz offset valid
        let hd_off = b.add_block(b"##HD", &[0, 0, 0, 0, 0, 0], &hd_data);
        assert_eq!(hd_off, 64);

        let tx_grp = b.add_tx("BMS_10ms");
        let tx_t = b.add_tx("time");
        let tx_v = b.add_tx("PackVoltage");
        let tx_u = b.add_tx("V");
        let cc_t = b.add_cc_linear(0.0, 0.01); // virtual master: 10 ms per record
        let cc_v = b.add_cc_linear(10.0, 0.5); // phys = raw * 0.5 + 10.0

        // Record layout: 2 bytes u16 LE (PackVoltage) + 1 invalidation byte (bit 0) -> stride 3
        let cn_v = b.add_block(
            b"##CN",
            &[0, 0, tx_v, 0, cc_v, 0, tx_u, 0],
            &make_cn_data(0, 0, 0, 0, 0, 16, 0x02, 0),
        );
        let cn_t = b.add_block(
            b"##CN",
            &[cn_v, 0, tx_t, 0, cc_t, 0, 0, 0],
            &make_cn_data(3, 1, 0, 0, 0, 0, 0, 0), // virtual master time
        );

        // 5 records split across 2 DZ chunks (even splitting record #2 across chunks!)
        let mut raw_all = Vec::new();
        let vals: [u16; 5] = [100, 200, 300, 400, 500];
        let invals: [u8; 5] = [0, 0, 1, 0, 0]; // record #2 marked invalid!
        for i in 0..5 {
            raw_all.extend_from_slice(&vals[i].to_le_bytes());
            raw_all.push(invals[i]);
        }
        // Split at byte 7 (middle of record #2!) to verify cross-chunk stitching + DZ transpose
        let dz1 = b.add_dz(&raw_all[..7], 1, 3);
        let dz2 = b.add_dz(&raw_all[7..], 0, 0);
        let dl_off = b.add_block(b"##DL", &[0, dz1, dz2], &[0u8; 8]);
        let hl_off = b.add_block(b"##HL", &[dl_off], &[0u8; 8]);

        let mut cg_data = vec![0u8; 32];
        cg_data[8..16].copy_from_slice(&5u64.to_le_bytes()); // cycle_count = 5
        cg_data[24..28].copy_from_slice(&2u32.to_le_bytes()); // data_bytes = 2
        cg_data[28..32].copy_from_slice(&1u32.to_le_bytes()); // inval_bytes = 1
        let cg_off = b.add_block(b"##CG", &[0, cn_t, tx_grp, 0, 0, 0], &cg_data);
        let dg_off = b.add_block(b"##DG", &[0, cg_off, hl_off, 0], &[0u8; 8]);
        b.patch_link(hd_off, 0, dg_off);

        std::fs::write(&path, &b.buf).unwrap();

        let mdf = open_mdf4(&path).unwrap();
        assert_eq!(mdf.version_num, 410);
        assert_eq!(mdf.groups.len(), 1);
        let g = &mdf.groups[0];
        assert_eq!(g.group_name, "BMS_10ms");
        assert_eq!(g.channels.len(), 1);
        assert_eq!(g.channels[0].name, "PackVoltage");
        assert_eq!(g.channels[0].unit, "V");
        assert!((g.cycle_ms.unwrap() - 10.0).abs() < 1e-6);

        let cancel = AtomicBool::new(false);
        let mut got_t = Vec::new();
        let mut got_v = Vec::new();
        stream_mdf4_group_signals(&mdf, g, &[0], &cancel, &|_| {}, |ts, cols| {
            got_t.extend_from_slice(ts);
            got_v.extend_from_slice(&cols[0]);
            Ok(())
        })
        .unwrap();

        assert_eq!(got_t.len(), 5);
        assert!((got_t[1] - got_t[0] - 0.01).abs() < 1e-6);
        assert_eq!(got_v[0], Some(60.0));
        assert_eq!(got_v[1], Some(110.0));
        assert_eq!(got_v[2], None); // invalidation bit = 1!
        assert_eq!(got_v[3], Some(210.0));
        assert_eq!(got_v[4], Some(260.0));
    }

    #[test]
    fn mdf4_unsorted_multi_cg_cc_enum_and_unified_open() {
        let dir = tempdir().unwrap();
        let path = dir.path().join("unsorted.mf4");
        let mut b = Mdf4Builder::new();

        let hd_data = vec![0u8; 32];
        let hd_off = b.add_block(b"##HD", &[0, 0, 0, 0, 0, 0], &hd_data);

        let tx_g1 = b.add_tx("FastGroup");
        let tx_g2 = b.add_tx("StateGroup");
        let tx_t = b.add_tx("t");
        let tx_rpm = b.add_tx("MotorRpm");
        let tx_st = b.add_tx("DriveMode");
        let tx_e0 = b.add_tx("IDLE");
        let tx_e1 = b.add_tx("DRIVE");

        // CC type 7 value-to-text enum: 0 -> "IDLE", 1 -> "DRIVE"
        let mut cc_enum_data = vec![0u8; 24 + 16];
        cc_enum_data[0] = 7;
        cc_enum_data[4..6].copy_from_slice(&2u16.to_le_bytes()); // ref_count = 2
        cc_enum_data[6..8].copy_from_slice(&2u16.to_le_bytes()); // val_count = 2
        cc_enum_data[24..32].copy_from_slice(&0.0f64.to_le_bytes());
        cc_enum_data[32..40].copy_from_slice(&1.0f64.to_le_bytes());
        let cc_enum = b.add_block(b"##CC", &[0, 0, 0, 0, tx_e0, tx_e1], &cc_enum_data);

        // CG1 (record_id=10): f64 time (8B) + f32 rpm (4B) = 12B
        let cn1_rpm = b.add_block(
            b"##CN",
            &[0, 0, tx_rpm, 0, 0, 0, 0, 0],
            &make_cn_data(0, 0, 4, 0, 8, 32, 0, 0),
        );
        let cn1_t = b.add_block(
            b"##CN",
            &[cn1_rpm, 0, tx_t, 0, 0, 0, 0, 0],
            &make_cn_data(2, 1, 4, 0, 0, 64, 0, 0),
        );

        // CG2 (record_id=20): f64 time (8B) + u8 mode (1B) = 9B
        let cn2_st = b.add_block(
            b"##CN",
            &[0, 0, tx_st, 0, cc_enum, 0, 0, 0],
            &make_cn_data(0, 0, 0, 0, 8, 8, 0, 0),
        );
        let cn2_t = b.add_block(
            b"##CN",
            &[cn2_st, 0, tx_t, 0, 0, 0, 0, 0],
            &make_cn_data(2, 1, 4, 0, 0, 64, 0, 0),
        );

        // Interleaved DT block with 2-byte LE record IDs
        let mut dt = Vec::new();
        for (rid, t, v1, v2) in [
            (10u16, 0.1f64, Some(1500.0f32), None),
            (20u16, 0.2f64, None, Some(0u8)),
            (10u16, 0.3f64, Some(2200.0f32), None),
            (20u16, 0.4f64, None, Some(1u8)),
        ] {
            dt.extend_from_slice(&rid.to_le_bytes());
            dt.extend_from_slice(&t.to_le_bytes());
            if let Some(rpm) = v1 {
                dt.extend_from_slice(&rpm.to_le_bytes());
            }
            if let Some(mode) = v2 {
                dt.push(mode);
            }
        }
        let dt_off = b.add_block(b"##DT", &[], &dt);

        let mut cg2_data = vec![0u8; 32];
        cg2_data[0..8].copy_from_slice(&20u64.to_le_bytes());
        cg2_data[8..16].copy_from_slice(&2u64.to_le_bytes());
        cg2_data[24..28].copy_from_slice(&9u32.to_le_bytes());
        let cg2_off = b.add_block(b"##CG", &[0, cn2_t, tx_g2, 0, 0, 0], &cg2_data);

        let mut cg1_data = vec![0u8; 32];
        cg1_data[0..8].copy_from_slice(&10u64.to_le_bytes());
        cg1_data[8..16].copy_from_slice(&2u64.to_le_bytes());
        cg1_data[24..28].copy_from_slice(&12u32.to_le_bytes());
        let cg1_off = b.add_block(b"##CG", &[cg2_off, cn1_t, tx_g1, 0, 0, 0], &cg1_data);

        let mut dg_data = vec![0u8; 8];
        dg_data[0] = 2; // 2-byte record ID
        let dg_off = b.add_block(b"##DG", &[0, cg1_off, dt_off, 0], &dg_data);
        b.patch_link(hd_off, 0, dg_off);
        std::fs::write(&path, &b.buf).unwrap();

        // Dispatch through unified mdf3::Mdf3File::open
        assert!(crate::mdf3::is_mdf3_path(&path));
        let mdf = crate::mdf3::Mdf3File::open(&path).unwrap();
        assert_eq!(mdf.groups.len(), 2);

        let plans = crate::mdf3::build_mdf_message_plans(&[mdf.clone()]);
        assert_eq!(plans.len(), 2);
        let state_plan = plans.iter().find(|p| p.name == "StateGroup").unwrap();
        assert_eq!(
            state_plan.signals[0].enum_values,
            vec![(0, "IDLE".to_string()), (1, "DRIVE".to_string())]
        );

        let cancel = AtomicBool::new(false);
        let mut rpms = Vec::new();
        mdf.stream_group_signals(&mdf.groups[0], &[0], &cancel, &|_| {}, |_ts, cols| {
            rpms.extend_from_slice(&cols[0]);
            Ok(())
        })
        .unwrap();
        assert_eq!(rpms, vec![Some(1500.0), Some(2200.0)]);

        let mut modes = Vec::new();
        mdf.stream_group_signals(&mdf.groups[1], &[0], &cancel, &|_| {}, |_ts, cols| {
            modes.extend_from_slice(&cols[0]);
            Ok(())
        })
        .unwrap();
        assert_eq!(modes, vec![Some(0.0), Some(1.0)]);
    }

    #[test]
    fn mdf4_header_version_gate_is_4xx_only() {
        let mut id = [0u8; 64];
        id[0..8].copy_from_slice(b"MDF     ");
        for (version, expected) in [
            (300u16, false),
            (320, false),
            (330, false),
            (399, false),
            (400, true),
            (410, true),
            (420, true),
            (499, true),
            (500, false),
            (600, false),
        ] {
            id[28..30].copy_from_slice(&version.to_le_bytes());
            assert_eq!(is_mdf4_header(&id), expected, "LE version {version}");
        }

        // Big-endian MDF 3.30 stores 0x014A; little-endian readers see 18945.
        // The upper bound must reject it instead of routing to the MDF 4 parser.
        let mut be_mdf3 = [0u8; 64];
        be_mdf3[0..8].copy_from_slice(b"MDF     ");
        be_mdf3[8..16].copy_from_slice(b"3.30    ");
        be_mdf3[28..30].copy_from_slice(&330u16.to_be_bytes());
        assert_eq!(u16::from_le_bytes([be_mdf3[28], be_mdf3[29]]), 18945);
        assert!(!is_mdf4_header(&be_mdf3));

        // Wrong file identifier is never MDF 4, whatever the version field says.
        id[28..30].copy_from_slice(&410u16.to_le_bytes());
        id[0..8].copy_from_slice(b"LOGG    ");
        assert!(!is_mdf4_header(&id));
    }
}
