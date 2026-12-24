//! Stage C (C1–C3): Native Rust Excel (`.xlsx`) & messy CSV streaming parser, previewer,
//! cleaning engine, and robust timestamp recognizer.
//!
//! Zero additional crates beyond existing `Cargo.toml` dependencies (`flate2`, `encoding_rs`,
//! `chrono`, `serde`, `serde_json`). Keeps full file decoding inside Rust; GUI preview is
//! strictly capped at <= 50 raw rows regardless of file size.

use std::collections::HashMap;
use std::fs::File;
use std::io::{Read, Seek, SeekFrom};
use std::path::Path;

use chrono::{NaiveDate, NaiveDateTime, NaiveTime, TimeZone, Timelike, Utc};
use encoding_rs::GB18030;
use flate2::read::DeflateDecoder;
use serde::{Deserialize, Serialize};

use crate::error::CoreError;

const MAX_ZIP_ENTRY_BYTES: usize = 256 * 1024 * 1024;
const MAX_PREVIEW_ROWS_CAP: usize = 50;

// ---------------------------------------------------------------------------
// Minimal SHA-256 (FIPS 180-4) so we need zero extra crates for header/file fingerprints
// ---------------------------------------------------------------------------
pub(crate) fn sha256_hex(data: &[u8]) -> String {
    const K: [u32; 64] = [
        0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
        0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
        0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
        0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
        0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
        0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
        0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
        0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
    ];
    let mut h: [u32; 8] = [
        0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a,
        0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19,
    ];
    let bit_len = (data.len() as u64).wrapping_mul(8);
    let mut buf = data.to_vec();
    buf.push(0x80);
    while (buf.len() % 64) != 56 {
        buf.push(0);
    }
    buf.extend_from_slice(&bit_len.to_be_bytes());

    for chunk in buf.chunks_exact(64) {
        let mut w = [0u32; 64];
        for i in 0..16 {
            w[i] = u32::from_be_bytes([
                chunk[i * 4],
                chunk[i * 4 + 1],
                chunk[i * 4 + 2],
                chunk[i * 4 + 3],
            ]);
        }
        for i in 16..64 {
            let s0 = w[i - 15].rotate_right(7) ^ w[i - 15].rotate_right(18) ^ (w[i - 15] >> 3);
            let s1 = w[i - 2].rotate_right(17) ^ w[i - 2].rotate_right(19) ^ (w[i - 2] >> 10);
            w[i] = w[i - 16]
                .wrapping_add(s0)
                .wrapping_add(w[i - 7])
                .wrapping_add(s1);
        }
        let [mut a, mut b, mut c, mut d, mut e, mut f, mut g, mut hh] = h;
        for i in 0..64 {
            let s1 = e.rotate_right(6) ^ e.rotate_right(11) ^ e.rotate_right(25);
            let ch = (e & f) ^ ((!e) & g);
            let t1 = hh
                .wrapping_add(s1)
                .wrapping_add(ch)
                .wrapping_add(K[i])
                .wrapping_add(w[i]);
            let s0 = a.rotate_right(2) ^ a.rotate_right(13) ^ a.rotate_right(22);
            let maj = (a & b) ^ (a & c) ^ (b & c);
            let t2 = s0.wrapping_add(maj);
            hh = g;
            g = f;
            f = e;
            e = d.wrapping_add(t1);
            d = c;
            c = b;
            b = a;
            a = t1.wrapping_add(t2);
        }
        for (slot, delta) in h.iter_mut().zip([a, b, c, d, e, f, g, hh]) {
            *slot = slot.wrapping_add(delta);
        }
    }
    let mut hex = String::with_capacity(64);
    for word in h {
        hex.push_str(&format!("{word:08x}"));
    }
    hex
}

pub(crate) fn compute_header_fingerprint(file_kind: &str, headers: &[String]) -> String {
    let mut norm = String::from(file_kind);
    for h in headers {
        norm.push('\x1f');
        norm.push_str(h.trim().to_lowercase().as_str());
    }
    sha256_hex(norm.as_bytes())
}

// ---------------------------------------------------------------------------
// Minimal safe ZIP reader (stored + deflate via flate2, ZIP32 & ZIP64)
// ---------------------------------------------------------------------------
#[derive(Debug, Clone)]
struct ZipEntry {
    method: u16,
    comp_size: u64,
    uncomp_size: u64,
    local_header_offset: u64,
}

struct SimpleZip {
    file: File,
    entries: HashMap<String, ZipEntry>,
}

impl SimpleZip {
    fn open(path: &Path) -> Result<Self, CoreError> {
        let mut file = File::open(path)
            .map_err(|e| CoreError::blf_open(format!("无法打开 Excel 文件 {}：{e}", path.display())))?;
        let file_len = file
            .metadata()
            .map_err(|e| CoreError::blf_open(format!("无法读取文件大小：{e}")))?
            .len();
        if file_len < 22 {
            return Err(CoreError::bad_config("无效的 .xlsx 文件（文件过短）"));
        }

        // Locate End of Central Directory (0x06054b50) within last 66 KiB
        let search_len = file_len.min(65557) as usize;
        file.seek(SeekFrom::Start(file_len - search_len as u64))
            .map_err(|e| CoreError::blf_open(e.to_string()))?;
        let mut tail = vec![0u8; search_len];
        file.read_exact(&mut tail)
            .map_err(|e| CoreError::blf_open(e.to_string()))?;

        let mut eocd_pos = None;
        for i in (0..=search_len.saturating_sub(22)).rev() {
            if &tail[i..i + 4] == b"PK\x05\x06" {
                let cmt_len = u16::from_le_bytes([tail[i + 20], tail[i + 21]]) as usize;
                if i + 22 + cmt_len == search_len {
                    eocd_pos = Some(i);
                    break;
                }
            }
        }
        let eocd = eocd_pos.ok_or_else(|| {
            CoreError::bad_config("无法解析 .xlsx（未找到 ZIP 中央目录，可能文件损坏或非 .xlsx 格式）")
        })?;
        let cd_size = u32::from_le_bytes([
            tail[eocd + 12],
            tail[eocd + 13],
            tail[eocd + 14],
            tail[eocd + 15],
        ]) as u64;
        let cd_offset = u32::from_le_bytes([
            tail[eocd + 16],
            tail[eocd + 17],
            tail[eocd + 18],
            tail[eocd + 19],
        ]) as u64;

        if cd_offset + cd_size > file_len || cd_size > 32 * 1024 * 1024 {
            return Err(CoreError::bad_config("无效的 .xlsx 中央目录范围"));
        }
        file.seek(SeekFrom::Start(cd_offset))
            .map_err(|e| CoreError::blf_open(e.to_string()))?;
        let mut cd = vec![0u8; cd_size as usize];
        file.read_exact(&mut cd)
            .map_err(|e| CoreError::blf_open(e.to_string()))?;

        let mut entries = HashMap::new();
        let mut p = 0usize;
        while p + 46 <= cd.len() {
            if &cd[p..p + 4] != b"PK\x01\x02" {
                break;
            }
            let method = u16::from_le_bytes([cd[p + 10], cd[p + 11]]);
            let mut comp_size =
                u32::from_le_bytes([cd[p + 20], cd[p + 21], cd[p + 22], cd[p + 23]]) as u64;
            let mut uncomp_size =
                u32::from_le_bytes([cd[p + 24], cd[p + 25], cd[p + 26], cd[p + 27]]) as u64;
            let name_len = u16::from_le_bytes([cd[p + 28], cd[p + 29]]) as usize;
            let extra_len = u16::from_le_bytes([cd[p + 30], cd[p + 31]]) as usize;
            let comment_len = u16::from_le_bytes([cd[p + 32], cd[p + 33]]) as usize;
            let mut lho =
                u32::from_le_bytes([cd[p + 42], cd[p + 43], cd[p + 44], cd[p + 45]]) as u64;

            if p + 46 + name_len + extra_len + comment_len > cd.len() {
                break;
            }
            let name = String::from_utf8_lossy(&cd[p + 46..p + 46 + name_len]).to_string();
            // Handle ZIP64 extra field (header ID 0x0001)
            let extra = &cd[p + 46 + name_len..p + 46 + name_len + extra_len];
            let mut ep = 0usize;
            while ep + 4 <= extra.len() {
                let eid = u16::from_le_bytes([extra[ep], extra[ep + 1]]);
                let esz = u16::from_le_bytes([extra[ep + 2], extra[ep + 3]]) as usize;
                if ep + 4 + esz > extra.len() {
                    break;
                }
                if eid == 0x0001 {
                    let mut off = ep + 4;
                    if uncomp_size == 0xFFFF_FFFF && off + 8 <= ep + 4 + esz {
                        uncomp_size = u64::from_le_bytes(extra[off..off + 8].try_into().unwrap());
                        off += 8;
                    }
                    if comp_size == 0xFFFF_FFFF && off + 8 <= ep + 4 + esz {
                        comp_size = u64::from_le_bytes(extra[off..off + 8].try_into().unwrap());
                        off += 8;
                    }
                    if lho == 0xFFFF_FFFF && off + 8 <= ep + 4 + esz {
                        lho = u64::from_le_bytes(extra[off..off + 8].try_into().unwrap());
                    }
                }
                ep += 4 + esz;
            }

            entries.insert(
                name,
                ZipEntry {
                    method,
                    comp_size,
                    uncomp_size,
                    local_header_offset: lho,
                },
            );
            p += 46 + name_len + extra_len + comment_len;
        }
        Ok(Self { file, entries })
    }

    fn read_entry(&mut self, name: &str) -> Result<Option<Vec<u8>>, CoreError> {
        let Some(ent) = self.entries.get(name).cloned() else {
            return Ok(None);
        };
        if ent.uncomp_size as usize > MAX_ZIP_ENTRY_BYTES {
            return Err(CoreError::bad_config(format!(
                ".xlsx 内部文件 {name} 超过安全大小限制（256 MiB）"
            )));
        }
        self.file
            .seek(SeekFrom::Start(ent.local_header_offset))
            .map_err(|e| CoreError::blf_open(e.to_string()))?;
        let mut lh = [0u8; 30];
        self.file
            .read_exact(&mut lh)
            .map_err(|e| CoreError::blf_open(e.to_string()))?;
        if &lh[0..4] != b"PK\x03\x04" {
            return Err(CoreError::bad_config(format!("损坏的 ZIP 条目：{name}")));
        }
        let fname_len = u16::from_le_bytes([lh[26], lh[27]]) as u64;
        let fextra_len = u16::from_le_bytes([lh[28], lh[29]]) as u64;
        self.file
            .seek(SeekFrom::Start(
                ent.local_header_offset + 30 + fname_len + fextra_len,
            ))
            .map_err(|e| CoreError::blf_open(e.to_string()))?;
        let mut comp = vec![0u8; ent.comp_size as usize];
        self.file
            .read_exact(&mut comp)
            .map_err(|e| CoreError::blf_open(e.to_string()))?;

        match ent.method {
            0 => Ok(Some(comp)),
            8 => {
                let dec = DeflateDecoder::new(&comp[..]);
                let mut out = Vec::with_capacity((ent.uncomp_size as usize).min(4 * 1024 * 1024));
                dec.take(MAX_ZIP_ENTRY_BYTES as u64 + 1)
                    .read_to_end(&mut out)
                    .map_err(|e| CoreError::bad_config(format!("解压 .xlsx 条目 {name} 失败：{e}")))?;
                if out.len() > MAX_ZIP_ENTRY_BYTES {
                    return Err(CoreError::bad_config("解压内容超过 256 MiB 安全限制"));
                }
                Ok(Some(out))
            }
            m => Err(CoreError::bad_config(format!("不支持的 ZIP 压缩方式：{m}"))),
        }
    }
}

// ---------------------------------------------------------------------------
// Minimal fast XML helpers for OOXML (.xlsx)
// ---------------------------------------------------------------------------
fn unescape_xml(s: &str) -> String {
    if !s.contains('&') {
        return s.to_string();
    }
    let mut out = String::with_capacity(s.len());
    let bytes = s.as_bytes();
    let mut i = 0;
    while i < bytes.len() {
        if bytes[i] == b'&' {
            if let Some(semi) = s[i..].find(';') {
                let ent = &s[i + 1..i + semi];
                match ent {
                    "amp" => out.push('&'),
                    "lt" => out.push('<'),
                    "gt" => out.push('>'),
                    "quot" => out.push('"'),
                    "apos" => out.push('\''),
                    _ if ent.starts_with('#') => {
                        let code = if let Some(hex) = ent.strip_prefix("#x").or_else(|| ent.strip_prefix("#X")) {
                            u32::from_str_radix(hex, 16).ok()
                        } else {
                            ent[1..].parse::<u32>().ok()
                        };
                        if let Some(ch) = code.and_then(char::from_u32) {
                            out.push(ch);
                        }
                    }
                    _ => {
                        out.push('&');
                        out.push_str(ent);
                        out.push(';');
                    }
                }
                i += semi + 1;
                continue;
            }
        }
        let ch = s[i..].chars().next().unwrap();
        out.push(ch);
        i += ch.len_utf8();
    }
    out
}

fn xml_attr<'a>(tag: &'a str, name: &str) -> Option<String> {
    let mut idx = 0usize;
    let b = tag.as_bytes();
    let needle = name.as_bytes();
    while idx + needle.len() + 2 < b.len() {
        if let Some(rel) = tag[idx..].find(name) {
            let pos = idx + rel;
            let prev_ok = pos == 0 || b[pos - 1].is_ascii_whitespace() || b[pos - 1] == b':';
            let after = pos + needle.len();
            if prev_ok && after < b.len() && b[after] == b'=' {
                let rest = tag[after + 1..].trim_start();
                if let Some(q) = rest.bytes().next() {
                    if q == b'"' || q == b'\'' {
                        let inner = &rest[1..];
                        if let Some(end) = inner.find(q as char) {
                            return Some(unescape_xml(&inner[..end]));
                        }
                    }
                }
            }
            idx = pos + needle.len();
        } else {
            break;
        }
    }
    None
}

fn col_ref_to_index(cell_ref: &str) -> Option<usize> {
    let mut col: usize = 0;
    let mut saw = false;
    for ch in cell_ref.bytes() {
        if ch.is_ascii_alphabetic() {
            saw = true;
            let v = (ch.to_ascii_uppercase() - b'A') as usize + 1;
            col = col.checked_mul(26)?.checked_add(v)?;
        } else {
            break;
        }
    }
    if saw && col > 0 {
        Some(col - 1)
    } else {
        None
    }
}

fn parse_shared_strings(xml: &str) -> Vec<String> {
    let mut out = Vec::new();
    let mut pos = 0usize;
    while let Some(si_start) = xml[pos..].find("<si") {
        let abs_start = pos + si_start;
        let Some(si_end_rel) = xml[abs_start..].find("</si>") else {
            break;
        };
        let body = &xml[abs_start..abs_start + si_end_rel];
        let mut combined = String::new();
        let mut tpos = 0usize;
        while let Some(ts) = body[tpos..].find("<t") {
            let a = tpos + ts;
            let Some(gt) = body[a..].find('>') else { break };
            let tag_head = &body[a..a + gt + 1];
            if tag_head.ends_with("/>") {
                tpos = a + gt + 1;
                continue;
            }
            let val_start = a + gt + 1;
            let Some(te) = body[val_start..].find("</t>") else { break };
            combined.push_str(&unescape_xml(&body[val_start..val_start + te]));
            tpos = val_start + te + 4;
        }
        out.push(combined);
        pos = abs_start + si_end_rel + 5;
    }
    out
}

#[derive(Debug, Clone)]
struct XlsxSheetInfo {
    name: String,
    index: usize,
    target: String,
}

fn parse_workbook_sheets(zip: &mut SimpleZip) -> Result<(Vec<XlsxSheetInfo>, bool), CoreError> {
    let wb_bytes = zip
        .read_entry("xl/workbook.xml")?
        .ok_or_else(|| CoreError::bad_config(".xlsx 缺少 xl/workbook.xml"))?;
    let wb_xml = String::from_utf8_lossy(&wb_bytes);
    let date1904 = wb_xml
        .find("<workbookPr")
        .and_then(|s| wb_xml[s..].find('>').map(|e| &wb_xml[s..s + e + 1]))
        .and_then(|tag| xml_attr(tag, "date1904"))
        .map(|v| v == "1" || v.eq_ignore_ascii_case("true"))
        .unwrap_or(false);

    let mut rels: HashMap<String, String> = HashMap::new();
    if let Some(rel_bytes) = zip.read_entry("xl/_rels/workbook.xml.rels")? {
        let rel_xml = String::from_utf8_lossy(&rel_bytes);
        let mut p = 0usize;
        while let Some(rs) = rel_xml[p..].find("<Relationship") {
            let a = p + rs;
            let Some(gt) = rel_xml[a..].find('>') else { break };
            let tag = &rel_xml[a..a + gt + 1];
            if let (Some(id), Some(target)) = (xml_attr(tag, "Id"), xml_attr(tag, "Target")) {
                let norm = target.trim_start_matches('/');
                let full = if norm.starts_with("xl/") {
                    norm.to_string()
                } else {
                    format!("xl/{norm}")
                };
                rels.insert(id, full);
            }
            p = a + gt + 1;
        }
    }

    let mut sheets = Vec::new();
    let mut p = 0usize;
    while let Some(ss) = wb_xml[p..].find("<sheet ") {
        let a = p + ss;
        let Some(gt) = wb_xml[a..].find('>') else { break };
        let tag = &wb_xml[a..a + gt + 1];
        if let Some(name) = xml_attr(tag, "name") {
            let rid = xml_attr(tag, "r:id").or_else(|| xml_attr(tag, "id"));
            let idx = sheets.len();
            let target = rid
                .and_then(|r| rels.get(&r).cloned())
                .unwrap_or_else(|| format!("xl/worksheets/sheet{}.xml", idx + 1));
            sheets.push(XlsxSheetInfo {
                name,
                index: idx,
                target,
            });
        }
        p = a + gt + 1;
    }
    if sheets.is_empty() {
        return Err(CoreError::bad_config(".xlsx 未包含任何工作表"));
    }
    Ok((sheets, date1904))
}

/// Stream worksheet rows from XML, invoking `cb(row_cells)` for every row.
/// Stops early if `cb` returns `false`.
fn stream_xlsx_sheet_rows<F>(xml: &str, shared: &[String], mut cb: F)
where
    F: FnMut(Vec<String>) -> bool,
{
    let mut pos = 0usize;
    while let Some(rs) = xml[pos..].find("<row") {
        let abs = pos + rs;
        let Some(gt) = xml[abs..].find('>') else { break };
        let open_tag = &xml[abs..abs + gt + 1];
        if open_tag.ends_with("/>") {
            if !cb(Vec::new()) {
                return;
            }
            pos = abs + gt + 1;
            continue;
        }
        let body_start = abs + gt + 1;
        let Some(re_rel) = xml[body_start..].find("</row>") else {
            break;
        };
        let row_body = &xml[body_start..body_start + re_rel];
        let mut cells: Vec<String> = Vec::new();
        let mut cp = 0usize;
        while let Some(cs) = row_body[cp..].find("<c") {
            let ca = cp + cs;
            let next_b = row_body.as_bytes().get(ca + 2).copied().unwrap_or(b' ');
            if next_b != b' ' && next_b != b'>' && next_b != b'/' {
                cp = ca + 2;
                continue;
            }
            let Some(cgt) = row_body[ca..].find('>') else { break };
            let ctag = &row_body[ca..ca + cgt + 1];
            let col_idx = xml_attr(ctag, "r")
                .and_then(|r| col_ref_to_index(&r))
                .unwrap_or(cells.len());
            if ctag.ends_with("/>") {
                if col_idx >= cells.len() {
                    cells.resize(col_idx + 1, String::new());
                }
                cp = ca + cgt + 1;
                continue;
            }
            let ctype = xml_attr(ctag, "t").unwrap_or_default();
            let c_inner_start = ca + cgt + 1;
            let Some(ce_rel) = row_body[c_inner_start..].find("</c>") else {
                break;
            };
            let c_inner = &row_body[c_inner_start..c_inner_start + ce_rel];
            let val = if ctype == "inlineStr" {
                let mut combined = String::new();
                let mut tp = 0usize;
                while let Some(ts) = c_inner[tp..].find("<t") {
                    let ta = tp + ts;
                    let Some(tgt) = c_inner[ta..].find('>') else { break };
                    let vs = ta + tgt + 1;
                    let Some(te) = c_inner[vs..].find("</t>") else { break };
                    combined.push_str(&unescape_xml(&c_inner[vs..vs + te]));
                    tp = vs + te + 4;
                }
                combined
            } else if let Some(vs) = c_inner.find("<v>") {
                let start = vs + 3;
                if let Some(ve) = c_inner[start..].find("</v>") {
                    let raw = unescape_xml(&c_inner[start..start + ve]);
                    if ctype == "s" {
                        raw.trim()
                            .parse::<usize>()
                            .ok()
                            .and_then(|idx| shared.get(idx))
                            .cloned()
                            .unwrap_or_default()
                    } else {
                        raw
                    }
                } else {
                    String::new()
                }
            } else {
                String::new()
            };

            if col_idx < 1024 {
                if col_idx >= cells.len() {
                    cells.resize(col_idx + 1, String::new());
                }
                cells[col_idx] = val;
            }
            cp = c_inner_start + ce_rel + 4;
        }
        if !cb(cells) {
            return;
        }
        pos = body_start + re_rel + 6;
    }
}

// ---------------------------------------------------------------------------
// Messy CSV decoder & splitter (UTF-8 BOM / UTF-8 / GB18030, auto-delimiter)
// ---------------------------------------------------------------------------
fn decode_csv_bytes(raw: &[u8], requested_enc: &str) -> (String, String, bool) {
    let has_bom = raw.starts_with(&[0xEF, 0xBB, 0xBF]);
    let slice = if has_bom { &raw[3..] } else { raw };
    if requested_enc.eq_ignore_ascii_case("gb18030") {
        let (txt, _, _) = GB18030.decode(slice);
        return (txt.into_owned(), "gb18030".to_string(), has_bom);
    }
    if let Ok(s) = std::str::from_utf8(slice) {
        let enc = if has_bom { "utf-8-sig" } else { "utf-8" };
        return (s.to_string(), enc.to_string(), has_bom);
    }
    let (txt, _, _) = GB18030.decode(slice);
    (txt.into_owned(), "gb18030".to_string(), has_bom)
}

fn detect_csv_delimiter(text: &str) -> char {
    let candidates = [',', '\t', ';'];
    let mut best = ',';
    let mut best_score = 0usize;
    for &delim in &candidates {
        let mut counts: Vec<usize> = Vec::new();
        for line in text.lines().take(60) {
            let trimmed = line.trim();
            if trimmed.is_empty() || trimmed.starts_with('#') || trimmed.starts_with("//") {
                continue;
            }
            let c = split_csv_line(trimmed, delim).len();
            if c >= 2 {
                counts.push(c);
            }
        }
        if counts.is_empty() {
            continue;
        }
        // Favor delimiters that consistently produce >= 2 columns
        let score = counts.iter().sum::<usize>() + counts.len() * 4;
        if score > best_score {
            best_score = score;
            best = delim;
        }
    }
    best
}

fn split_csv_line(line: &str, delim: char) -> Vec<String> {
    let mut out = Vec::new();
    let mut cur = String::new();
    let mut in_quotes = false;
    let mut chars = line.chars().peekable();
    while let Some(ch) = chars.next() {
        if in_quotes {
            if ch == '"' {
                if chars.peek() == Some(&'"') {
                    cur.push('"');
                    chars.next();
                } else {
                    in_quotes = false;
                }
            } else {
                cur.push(ch);
            }
        } else if ch == '"' && cur.trim().is_empty() {
            cur.clear();
            in_quotes = true;
        } else if ch == delim {
            out.push(std::mem::take(&mut cur));
        } else {
            cur.push(ch);
        }
    }
    out.push(cur);
    out
}

// ---------------------------------------------------------------------------
// Cleaning & Timestamp parsing
// ---------------------------------------------------------------------------
#[derive(Debug, Clone, Deserialize, Serialize)]
pub struct CleaningConfig {
    #[serde(default = "default_true")]
    pub strip_backticks: bool,
    #[serde(default = "default_true")]
    pub strip_quotes: bool,
    #[serde(default = "default_true")]
    pub strip_whitespace: bool,
    #[serde(default = "default_true")]
    pub skip_empty_rows: bool,
    #[serde(default = "default_comment_prefixes")]
    pub comment_prefixes: Vec<String>,
    /// 剥离时间字符串末尾的单位后缀（如 `s` / `sec` / `seconds`），仅当前一个字符是数字时生效。
    #[serde(default = "default_true")]
    pub strip_time_suffix: bool,
}

fn default_true() -> bool {
    true
}

fn default_comment_prefixes() -> Vec<String> {
    vec!["#".to_string(), "//".to_string()]
}

impl Default for CleaningConfig {
    fn default() -> Self {
        Self {
            strip_backticks: true,
            strip_quotes: true,
            strip_whitespace: true,
            skip_empty_rows: true,
            comment_prefixes: default_comment_prefixes(),
            strip_time_suffix: true,
        }
    }
}

/// 剥离时间值末尾的单位后缀（`s` / `sec` / `secs` / `second` / `seconds`）。
/// 只有后缀前一个非空字符是数字时才剥离，避免误伤普通文本（如 `status` / `12ms`）。
pub(crate) fn strip_trailing_time_unit(s: &str) -> Option<&str> {
    let trimmed = s.trim_end();
    let lower = trimmed.to_ascii_lowercase();
    for suffix in ["seconds", "second", "secs", "sec", "s"] {
        if lower.ends_with(suffix) && trimmed.len() > suffix.len() {
            let head = trimmed[..trimmed.len() - suffix.len()].trim_end();
            if head.chars().last().is_some_and(|c| c.is_ascii_digit()) {
                return Some(head);
            }
        }
    }
    None
}

pub(crate) fn clean_cell(raw: &str, cfg: &CleaningConfig) -> String {
    let mut s = raw.to_string();
    if cfg.strip_whitespace {
        s = s.trim().to_string();
    }
    // Strip wrapping backticks / paired quotes (repeat twice for nested ` "..." `)
    for _ in 0..2 {
        if cfg.strip_backticks && s.len() >= 2 && s.starts_with('`') && s.ends_with('`') {
            s = s[1..s.len() - 1].to_string();
        }
        if cfg.strip_quotes && s.len() >= 2 {
            let b = s.as_bytes();
            if (b[0] == b'"' && b[b.len() - 1] == b'"') || (b[0] == b'\'' && b[b.len() - 1] == b'\'') {
                s = s[1..s.len() - 1].to_string();
            }
        }
        if cfg.strip_whitespace {
            s = s.trim().to_string();
        }
    }
    if cfg.strip_time_suffix {
        // 最多剥两轮，容忍 "33.0s sec" 这类拼接写法。
        for _ in 0..2 {
            match strip_trailing_time_unit(&s) {
                Some(head) => s = head.to_string(),
                None => break,
            }
        }
    }
    s
}

pub(crate) fn is_comment_or_empty_row(row: &[String], cfg: &CleaningConfig) -> bool {
    let first_non_empty = row
        .iter()
        .map(|c| c.trim())
        .find(|c| !c.is_empty());
    let Some(first) = first_non_empty else {
        return cfg.skip_empty_rows;
    };
    cfg.comment_prefixes
        .iter()
        .any(|p| !p.is_empty() && first.starts_with(p.as_str()))
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ParsedTimeKind {
    AbsoluteUnixS,
    RelativeS,
}

fn parse_naive_datetime_flexible(s: &str, format_hint: &str) -> Option<f64> {
    let trimmed = s.trim();
    if trimmed.is_empty() {
        return None;
    }
    // RFC 3339 with explicit Z or offset
    if let Ok(dt) = chrono::DateTime::parse_from_rfc3339(trimmed) {
        return Some(dt.timestamp() as f64 + dt.timestamp_subsec_nanos() as f64 * 1e-9);
    }
    let fmts: &[&str] = match format_hint {
        "iso" => &[
            "%Y-%m-%d %H:%M:%S%.f",
            "%Y-%m-%dT%H:%M:%S%.f",
            "%Y-%m-%d %H:%M:%S",
            "%Y-%m-%dT%H:%M:%S",
        ],
        "slash_ymd" => &[
            "%Y/%m/%d %H:%M:%S%.f",
            "%Y/%m/%d %H:%M:%S",
            "%Y/%m/%dT%H:%M:%S%.f",
        ],
        "compact_ymd" => &["%Y%m%d%H%M%S%.f", "%Y%m%d%H%M%S", "%Y%m%d_%H%M%S%.f"],
        _ => &[
            "%Y-%m-%d %H:%M:%S%.f",
            "%Y-%m-%dT%H:%M:%S%.f",
            "%Y/%m/%d %H:%M:%S%.f",
            "%Y-%m-%d %H:%M:%S",
            "%Y/%m/%d %H:%M:%S",
            "%Y%m%d%H%M%S%.f",
            "%Y%m%d%H%M%S",
        ],
    };
    for f in fmts {
        if let Ok(ndt) = NaiveDateTime::parse_from_str(trimmed, f) {
            let dt = Utc.from_utc_datetime(&ndt);
            return Some(dt.timestamp() as f64 + dt.timestamp_subsec_nanos() as f64 * 1e-9);
        }
    }
    None
}

fn parse_time_of_day_seconds(s: &str) -> Option<f64> {
    let t = s.trim();
    if let Ok(v) = t.parse::<f64>() {
        if v.is_finite() && (0.0..1.0).contains(&v) {
            return Some(v * 86400.0);
        }
    }
    for f in ["%H:%M:%S%.f", "%H:%M:%S", "%H:%M"] {
        if let Ok(nt) = NaiveTime::parse_from_str(t, f) {
            let secs = nt.num_seconds_from_midnight() as f64 + nt.nanosecond() as f64 * 1e-9;
            return Some(secs);
        }
    }
    None
}

fn parse_date_only_unix(s: &str, date1904: bool) -> Option<f64> {
    let t = s.trim();
    if let Ok(v) = t.parse::<f64>() {
        if v.is_finite() && (20000.0..=80000.0).contains(&v) {
            let base = if date1904 { 24107.0 } else { 25569.0 };
            return Some((v.floor() - base) * 86400.0);
        }
    }
    for f in ["%Y-%m-%d", "%Y/%m/%d", "%Y%m%d"] {
        if let Ok(nd) = NaiveDate::parse_from_str(t, f) {
            if let Some(ndt) = nd.and_hms_opt(0, 0, 0) {
                return Some(Utc.from_utc_datetime(&ndt).timestamp() as f64);
            }
        }
    }
    None
}

pub(crate) fn parse_timestamp_cell(
    raw: &str,
    date_raw: Option<&str>,
    fmt: &str,
    date1904: bool,
    tz_offset_s: i64,
    cleaning: &CleaningConfig,
) -> Option<(f64, ParsedTimeKind)> {
    let cleaned = clean_cell(raw, cleaning);
    if cleaned.is_empty() {
        return None;
    }

    // Dual-column Date + Time merge
    if let Some(d_raw) = date_raw {
        let d_clean = clean_cell(d_raw, cleaning);
        if !d_clean.is_empty() {
            if let (Some(d_unix), Some(tod_s)) = (
                parse_date_only_unix(&d_clean, date1904),
                parse_time_of_day_seconds(&cleaned),
            ) {
                return Some((d_unix + tod_s - tz_offset_s as f64, ParsedTimeKind::AbsoluteUnixS));
            }
            let combined = format!("{d_clean} {cleaned}");
            if let Some(u) = parse_naive_datetime_flexible(&combined, "auto") {
                return Some((u - tz_offset_s as f64, ParsedTimeKind::AbsoluteUnixS));
            }
        }
        return None;
    }

    if let Some(pattern) = fmt.strip_prefix("custom:") {
        // 类似 Excel 的「自定义时间格式」：与预览走同一个解析函数。
        return crate::excel_time_format::parse_excel_datetime(&cleaned, pattern)
            .map(|u| (u - tz_offset_s as f64, ParsedTimeKind::AbsoluteUnixS));
    }
    match fmt {
        "iso" | "slash_ymd" | "compact_ymd" => {
            parse_naive_datetime_flexible(&cleaned, fmt)
                .map(|u| (u - tz_offset_s as f64, ParsedTimeKind::AbsoluteUnixS))
        }
        "excel_serial_1900" => {
            let v: f64 = cleaned.parse().ok()?;
            if v.is_finite() && (20000.0..=80000.0).contains(&v) {
                Some(((v - 25569.0) * 86400.0 - tz_offset_s as f64, ParsedTimeKind::AbsoluteUnixS))
            } else {
                None
            }
        }
        "excel_serial_1904" => {
            let v: f64 = cleaned.parse().ok()?;
            if v.is_finite() && (20000.0..=80000.0).contains(&v) {
                Some(((v - 24107.0) * 86400.0 - tz_offset_s as f64, ParsedTimeKind::AbsoluteUnixS))
            } else {
                None
            }
        }
        "unix_s" => {
            let v: f64 = cleaned.parse().ok()?;
            if v.is_finite() && (9e8..=3e10).contains(&v) {
                Some((v, ParsedTimeKind::AbsoluteUnixS))
            } else {
                None
            }
        }
        "unix_ms" => {
            let v: f64 = cleaned.parse().ok()?;
            if v.is_finite() && (9e11..=3e13).contains(&v) {
                Some((v * 1e-3, ParsedTimeKind::AbsoluteUnixS))
            } else {
                None
            }
        }
        "unix_us" => {
            let v: f64 = cleaned.parse().ok()?;
            if v.is_finite() && (9e14..=3e16).contains(&v) {
                Some((v * 1e-6, ParsedTimeKind::AbsoluteUnixS))
            } else {
                None
            }
        }
        "relative_s" => {
            let v: f64 = cleaned.parse().ok()?;
            v.is_finite().then_some((v, ParsedTimeKind::RelativeS))
        }
        "relative_ms" => {
            let v: f64 = cleaned.parse().ok()?;
            v.is_finite().then_some((v * 1e-3, ParsedTimeKind::RelativeS))
        }
        _ => {
            // Auto detection (never misclassify ordinary small floats as absolute Excel/Unix dates!)
            if let Some(u) = parse_naive_datetime_flexible(&cleaned, "auto") {
                return Some((u - tz_offset_s as f64, ParsedTimeKind::AbsoluteUnixS));
            }
            if let Ok(v) = cleaned.parse::<f64>() {
                if v.is_finite() {
                    if (9e14..=3e16).contains(&v) {
                        return Some((v * 1e-6, ParsedTimeKind::AbsoluteUnixS));
                    }
                    if (9e11..=3e13).contains(&v) {
                        return Some((v * 1e-3, ParsedTimeKind::AbsoluteUnixS));
                    }
                    if (9e8..=3e10).contains(&v) {
                        return Some((v, ParsedTimeKind::AbsoluteUnixS));
                    }
                    if (20000.0..=80000.0).contains(&v) {
                        let base = if date1904 { 24107.0 } else { 25569.0 };
                        return Some(((v - base) * 86400.0 - tz_offset_s as f64, ParsedTimeKind::AbsoluteUnixS));
                    }
                    // Not an absolute (Unix / Excel) timestamp: treat as a relative
                    // second offset, exactly like the explicit "relative_s" format.
                    // Bench logs commonly start at 0.000; auto must not reject them.
                    return Some((v, ParsedTimeKind::RelativeS));
                }
            }
            None
        }
    }
}

// ---------------------------------------------------------------------------
// Public API Structs: Inspect & Load
// ---------------------------------------------------------------------------
#[derive(Debug, Clone, Serialize)]
pub struct ExternalSheetMeta {
    pub name: String,
    pub index: usize,
    pub valid_rows: usize,
    pub total_rows: usize,
}

#[derive(Debug, Clone, Serialize)]
pub struct TimeCandidate {
    pub col_index: usize,
    pub date_col_index: Option<usize>,
    pub name: String,
    pub format: String,
    pub is_relative: bool,
    pub success_rate: f64,
    pub monotonic_rate: f64,
    pub score: f64,
    pub sample_raw: String,
    pub sample_parsed: String,
    pub ambiguous: bool,
    pub warning: Option<String>,
}

#[derive(Debug, Clone, Serialize)]
pub struct ExternalInspectResult {
    pub file_path: String,
    pub file_kind: String,
    pub file_sha256: String,
    pub file_size: u64,
    pub encoding: String,
    pub has_bom: bool,
    pub delimiter: String,
    pub date1904: bool,
    pub sheets: Vec<ExternalSheetMeta>,
    pub selected_sheet: Option<String>,
    pub preview_rows: Vec<Vec<String>>,
    pub suggested_header_row: usize,
    pub header_columns: Vec<String>,
    pub header_fingerprint: String,
    pub time_candidates: Vec<TimeCandidate>,
}

fn suggest_header_row(rows: &[Vec<String>], cfg: &CleaningConfig) -> usize {
    for (idx, row) in rows.iter().enumerate() {
        if is_comment_or_empty_row(row, cfg) {
            continue;
        }
        let non_empty: Vec<String> = row
            .iter()
            .map(|c| clean_cell(c, cfg))
            .filter(|c| !c.is_empty())
            .collect();
        if non_empty.len() < 2 {
            continue;
        }
        // A header row typically has non-numeric text labels
        let text_count = non_empty.iter().filter(|c| c.parse::<f64>().is_err()).count();
        if text_count >= 2 && (text_count * 2 >= non_empty.len()) {
            return idx;
        }
    }
    0
}

fn detect_time_candidates(
    rows: &[Vec<String>],
    header_row: usize,
    date1904: bool,
    cfg: &CleaningConfig,
) -> Vec<TimeCandidate> {
    let headers = rows.get(header_row).cloned().unwrap_or_default();
    let data_rows: Vec<&Vec<String>> = rows
        .iter()
        .skip(header_row + 1)
        .filter(|r| !is_comment_or_empty_row(r, cfg))
        .collect();
    if data_rows.is_empty() {
        return Vec::new();
    }
    let max_cols = headers
        .len()
        .max(data_rows.iter().map(|r| r.len()).max().unwrap_or(0));

    let abs_formats = [
        ("iso", false),
        ("slash_ymd", false),
        ("compact_ymd", false),
        ("unix_us", false),
        ("unix_ms", false),
        ("unix_s", false),
        (if date1904 { "excel_serial_1904" } else { "excel_serial_1900" }, false),
    ];

    let mut cands: Vec<TimeCandidate> = Vec::new();

    // 1. Single-column absolute & relative time scoring
    for col in 0..max_cols {
        let col_name = headers
            .get(col)
            .map(|h| clean_cell(h, cfg))
            .unwrap_or_else(|| format!("Col{col}"));
        let low_name = col_name.to_lowercase();
        let name_looks_time = ["time", "date", "stamp", "ts", "时间", "日期", "时刻"]
            .iter()
            .any(|k| low_name.contains(k));

        let mut best_abs: Option<TimeCandidate> = None;
        for &(fmt_name, is_rel) in &abs_formats {
            let mut vals = Vec::new();
            let mut first_raw = String::new();
            for r in &data_rows {
                let raw = r.get(col).map(|s| s.as_str()).unwrap_or("");
                if let Some((t, _)) = parse_timestamp_cell(raw, None, fmt_name, date1904, 0, cfg) {
                    if first_raw.is_empty() {
                        first_raw = raw.to_string();
                    }
                    vals.push(t);
                }
            }
            let sr = vals.len() as f64 / data_rows.len() as f64;
            if sr < 0.7 {
                continue;
            }
            let mono = if vals.len() >= 2 {
                let inc = vals.windows(2).filter(|w| w[1] >= w[0]).count();
                inc as f64 / (vals.len() - 1) as f64
            } else {
                1.0
            };
            let is_numeric_abs = fmt_name.starts_with("unix_") || fmt_name.starts_with("excel_");
            // Guard against misidentifying ordinary voltages/counters unless column looks like time or monotonic
            if is_numeric_abs && mono < 0.85 && !name_looks_time {
                continue;
            }
            let bonus = if name_looks_time { 0.25 } else { 0.0 } + if !is_numeric_abs { 0.15 } else { 0.0 };
            let score = sr * 0.5 + mono * 0.35 + bonus;
            let ambiguous = is_numeric_abs && !name_looks_time;
            let warning = if ambiguous {
                Some(format!("列 '{col_name}' 识别为数值时间戳 ({fmt_name})，请人工核对非普通测量数值"))
            } else {
                None
            };
            let sample_parsed = vals
                .first()
                .and_then(|&u| {
                    let secs = u.floor() as i64;
                    let nanos = ((u - secs as f64) * 1e9).round().clamp(0.0, 999_999_999.0) as u32;
                    Utc.timestamp_opt(secs, nanos).single().map(|dt| dt.format("%Y-%m-%d %H:%M:%S%.3f").to_string())
                })
                .unwrap_or_default();
            let cand = TimeCandidate {
                col_index: col,
                date_col_index: None,
                name: col_name.clone(),
                format: fmt_name.to_string(),
                is_relative: is_rel,
                success_rate: sr,
                monotonic_rate: mono,
                score,
                sample_raw: first_raw,
                sample_parsed,
                ambiguous,
                warning,
            };
            if best_abs.as_ref().map(|b| cand.score > b.score).unwrap_or(true) {
                best_abs = Some(cand);
            }
        }
        if let Some(c) = best_abs {
            cands.push(c);
            continue;
        }

        // Check relative time candidate (only if name looks like time or strictly increasing small numbers)
        if name_looks_time {
            let mut vals = Vec::new();
            let mut first_raw = String::new();
            for r in &data_rows {
                let raw = r.get(col).map(|s| s.as_str()).unwrap_or("");
                if let Some((t, _)) = parse_timestamp_cell(raw, None, "relative_s", date1904, 0, cfg) {
                    if first_raw.is_empty() {
                        first_raw = raw.to_string();
                    }
                    vals.push(t);
                }
            }
            let sr = vals.len() as f64 / data_rows.len() as f64;
            if sr >= 0.8 {
                let mono = if vals.len() >= 2 {
                    vals.windows(2).filter(|w| w[1] >= w[0]).count() as f64 / (vals.len() - 1) as f64
                } else {
                    1.0
                };
                if mono >= 0.9 {
                    let fmt = if low_name.contains("ms") { "relative_ms" } else { "relative_s" };
                    cands.push(TimeCandidate {
                        col_index: col,
                        date_col_index: None,
                        name: col_name,
                        format: fmt.to_string(),
                        is_relative: true,
                        success_rate: sr,
                        monotonic_rate: mono,
                        score: sr * 0.45 + mono * 0.30 + 0.1,
                        sample_raw: first_raw,
                        sample_parsed: format!("+{:.3}s", vals.first().copied().unwrap_or(0.0)),
                        ambiguous: false,
                        warning: Some("仅含相对时间，请配置绝对起点或手动 Δt 对齐".to_string()),
                    });
                }
            }
        }
    }

    // 2. Dual-column `Date + Time` pair detection
    for dcol in 0..max_cols {
        let mut d_ok = 0usize;
        for r in &data_rows {
            let raw = r.get(dcol).map(|s| clean_cell(s, cfg)).unwrap_or_default();
            if parse_date_only_unix(&raw, date1904).is_some() {
                d_ok += 1;
            }
        }
        if (d_ok as f64 / data_rows.len() as f64) < 0.8 {
            continue;
        }
        for tcol in 0..max_cols {
            if tcol == dcol {
                continue;
            }
            let mut vals = Vec::new();
            let mut first_raw = String::new();
            for r in &data_rows {
                let dr = r.get(dcol).map(|s| s.as_str()).unwrap_or("");
                let tr = r.get(tcol).map(|s| s.as_str()).unwrap_or("");
                if let Some((t, _)) = parse_timestamp_cell(tr, Some(dr), "auto", date1904, 0, cfg) {
                    if first_raw.is_empty() {
                        first_raw = format!("{dr} {tr}");
                    }
                    vals.push(t);
                }
            }
            let sr = vals.len() as f64 / data_rows.len() as f64;
            if sr < 0.8 {
                continue;
            }
            let mono = if vals.len() >= 2 {
                vals.windows(2).filter(|w| w[1] >= w[0]).count() as f64 / (vals.len() - 1) as f64
            } else {
                1.0
            };
            let dn = headers.get(dcol).map(|h| clean_cell(h, cfg)).unwrap_or_else(|| format!("Col{dcol}"));
            let tn = headers.get(tcol).map(|h| clean_cell(h, cfg)).unwrap_or_else(|| format!("Col{tcol}"));
            let sample_parsed = vals
                .first()
                .and_then(|&u| {
                    let secs = u.floor() as i64;
                    let nanos = ((u - secs as f64) * 1e9).round().clamp(0.0, 999_999_999.0) as u32;
                    Utc.timestamp_opt(secs, nanos).single().map(|dt| dt.format("%Y-%m-%d %H:%M:%S%.3f").to_string())
                })
                .unwrap_or_default();
            cands.push(TimeCandidate {
                col_index: tcol,
                date_col_index: Some(dcol),
                name: format!("{dn} + {tn}"),
                format: "auto".to_string(),
                is_relative: false,
                success_rate: sr,
                monotonic_rate: mono,
                score: sr * 0.5 + mono * 0.35 + 0.30,
                sample_raw: first_raw,
                sample_parsed,
                ambiguous: false,
                warning: None,
            });
        }
    }

    cands.sort_by(|a, b| {
        b.score
            .partial_cmp(&a.score)
            .unwrap_or(std::cmp::Ordering::Equal)
            .then_with(|| a.col_index.cmp(&b.col_index))
    });
    cands
}

pub fn inspect_external_table_impl(
    path: &Path,
    requested_sheet: Option<&str>,
    max_preview_rows: usize,
) -> Result<ExternalInspectResult, CoreError> {
    if !path.is_file() {
        return Err(CoreError::blf_open(format!("找不到外部数据文件：{}", path.display())));
    }
    let raw_bytes = std::fs::read(path)
        .map_err(|e| CoreError::blf_open(format!("读取外部数据文件失败：{e}")))?;
    let file_size = raw_bytes.len() as u64;
    let file_sha256 = sha256_hex(&raw_bytes);
    let preview_cap = max_preview_rows.clamp(1, MAX_PREVIEW_ROWS_CAP);
    let ext = path
        .extension()
        .and_then(|s| s.to_str())
        .unwrap_or("")
        .to_lowercase();
    let cfg = CleaningConfig::default();

    if ext == "xls" {
        // 旧版 BIFF .xls：经 calamine 转成与 .xlsx 相同的单元格矩阵后走同一套识别。
        let sheets = crate::external_xls::read_xls_sheets(path)
            .map_err(|e| CoreError::blf_open(format!("读取外部数据文件失败：{e}")))?;
        let mut sheet_metas: Vec<ExternalSheetMeta> = Vec::new();
        let mut previews_by_sheet: HashMap<String, Vec<Vec<String>>> = HashMap::new();
        for (index, (name, rows)) in sheets.iter().enumerate() {
            let mut valid_rows = 0usize;
            for row in rows.iter() {
                let non_empty = row.iter().filter(|c| !c.trim().is_empty()).count();
                if non_empty >= 2 && !is_comment_or_empty_row(row, &cfg) {
                    valid_rows += 1;
                }
            }
            sheet_metas.push(ExternalSheetMeta {
                name: name.clone(),
                index,
                valid_rows,
                total_rows: rows.len(),
            });
            previews_by_sheet
                .insert(name.clone(), rows.iter().take(preview_cap).cloned().collect());
        }
        let selected_name = if let Some(req) = requested_sheet.filter(|s| !s.is_empty()) {
            if previews_by_sheet.contains_key(req) {
                req.to_string()
            } else {
                return Err(CoreError::bad_config(format!("工作簿中不存在工作表：{req}")));
            }
        } else {
            sheet_metas
                .iter()
                .max_by(|a, b| a.valid_rows.cmp(&b.valid_rows).then_with(|| b.index.cmp(&a.index)))
                .map(|m| m.name.clone())
                .unwrap_or_else(|| sheet_metas[0].name.clone())
        };
        let preview_rows = previews_by_sheet.remove(&selected_name).unwrap_or_default();
        let header_row = suggest_header_row(&preview_rows, &cfg);
        let header_columns: Vec<String> = preview_rows
            .get(header_row)
            .map(|r| r.iter().map(|c| clean_cell(c, &cfg)).collect())
            .unwrap_or_default();
        let header_fp = compute_header_fingerprint("xlsx", &header_columns);
        let time_candidates = detect_time_candidates(&preview_rows, header_row, false, &cfg);
        return Ok(ExternalInspectResult {
            file_path: path.to_string_lossy().to_string(),
            file_kind: "xlsx".to_string(),
            file_sha256,
            file_size,
            encoding: "utf-8".to_string(),
            has_bom: false,
            delimiter: String::new(),
            date1904: false,
            sheets: sheet_metas,
            selected_sheet: Some(selected_name),
            preview_rows,
            suggested_header_row: header_row,
            header_columns,
            header_fingerprint: header_fp,
            time_candidates,
        });
    }

    if ext == "xlsx" {
        let mut zip = SimpleZip::open(path)?;
        let (sheet_infos, date1904) = parse_workbook_sheets(&mut zip)?;
        let shared = match zip.read_entry("xl/sharedStrings.xml")? {
            Some(b) => parse_shared_strings(&String::from_utf8_lossy(&b)),
            None => Vec::new(),
        };

        let mut sheet_metas: Vec<ExternalSheetMeta> = Vec::new();
        let mut previews_by_sheet: HashMap<String, Vec<Vec<String>>> = HashMap::new();

        for sinfo in &sheet_infos {
            let mut total_rows = 0usize;
            let mut valid_rows = 0usize;
            let mut preview: Vec<Vec<String>> = Vec::new();
            if let Some(sbytes) = zip.read_entry(&sinfo.target)? {
                let sxml = String::from_utf8_lossy(&sbytes);
                stream_xlsx_sheet_rows(&sxml, &shared, |row| {
                    total_rows += 1;
                    let non_empty = row.iter().filter(|c| !c.trim().is_empty()).count();
                    if non_empty >= 2 && !is_comment_or_empty_row(&row, &cfg) {
                        valid_rows += 1;
                    }
                    if preview.len() < preview_cap {
                        preview.push(row);
                    }
                    true
                });
            }
            sheet_metas.push(ExternalSheetMeta {
                name: sinfo.name.clone(),
                index: sinfo.index,
                valid_rows,
                total_rows,
            });
            previews_by_sheet.insert(sinfo.name.clone(), preview);
        }

        // Auto-select sheet with most valid data rows (tie -> original workbook order)
        let selected_name = if let Some(req) = requested_sheet.filter(|s| !s.is_empty()) {
            if previews_by_sheet.contains_key(req) {
                req.to_string()
            } else {
                return Err(CoreError::bad_config(format!("工作簿中不存在工作表：{req}")));
            }
        } else {
            sheet_metas
                .iter()
                .max_by(|a, b| a.valid_rows.cmp(&b.valid_rows).then_with(|| b.index.cmp(&a.index)))
                .map(|m| m.name.clone())
                .unwrap_or_else(|| sheet_infos[0].name.clone())
        };

        let preview_rows = previews_by_sheet.remove(&selected_name).unwrap_or_default();
        let header_row = suggest_header_row(&preview_rows, &cfg);
        let header_columns: Vec<String> = preview_rows
            .get(header_row)
            .map(|r| r.iter().map(|c| clean_cell(c, &cfg)).collect())
            .unwrap_or_default();
        let header_fp = compute_header_fingerprint("xlsx", &header_columns);
        let time_candidates = detect_time_candidates(&preview_rows, header_row, date1904, &cfg);

        Ok(ExternalInspectResult {
            file_path: path.to_string_lossy().to_string(),
            file_kind: "xlsx".to_string(),
            file_sha256,
            file_size,
            encoding: "utf-8".to_string(),
            has_bom: false,
            delimiter: String::new(),
            date1904,
            sheets: sheet_metas,
            selected_sheet: Some(selected_name),
            preview_rows,
            suggested_header_row: header_row,
            header_columns,
            header_fingerprint: header_fp,
            time_candidates,
        })
    } else {
        // CSV / TSV
        let (text, encoding, has_bom) = decode_csv_bytes(&raw_bytes, "auto");
        let delim = detect_csv_delimiter(&text);
        let mut preview_rows: Vec<Vec<String>> = Vec::new();
        for line in text.lines() {
            if preview_rows.len() >= preview_cap {
                break;
            }
            preview_rows.push(split_csv_line(line, delim));
        }
        let header_row = suggest_header_row(&preview_rows, &cfg);
        let header_columns: Vec<String> = preview_rows
            .get(header_row)
            .map(|r| r.iter().map(|c| clean_cell(c, &cfg)).collect())
            .unwrap_or_default();
        let header_fp = compute_header_fingerprint("csv", &header_columns);
        let time_candidates = detect_time_candidates(&preview_rows, header_row, false, &cfg);

        Ok(ExternalInspectResult {
            file_path: path.to_string_lossy().to_string(),
            file_kind: "csv".to_string(),
            file_sha256,
            file_size,
            encoding,
            has_bom,
            delimiter: delim.to_string(),
            date1904: false,
            sheets: Vec::new(),
            selected_sheet: None,
            preview_rows,
            suggested_header_row: header_row,
            header_columns,
            header_fingerprint: header_fp,
            time_candidates,
        })
    }
}

// ---------------------------------------------------------------------------
// Full streaming load according to a declarative spec/recipe
// ---------------------------------------------------------------------------
#[derive(Debug, Clone, Deserialize, Serialize)]
pub struct ExternalColumnSpec {
    pub index: usize,
    pub key: String,
    pub name: String,
    #[serde(default)]
    pub unit: String,
}

#[derive(Debug, Clone, Deserialize)]
pub struct ExternalLoadSpec {
    pub source_id: String,
    pub path: String,
    #[serde(default)]
    pub sheet_name: Option<String>,
    #[serde(default = "default_auto")]
    pub encoding: String,
    #[serde(default = "default_auto")]
    pub delimiter: String,
    #[serde(default)]
    pub header_row: usize,
    #[serde(default)]
    pub data_start_row: Option<usize>,
    #[serde(default)]
    pub cleaning: CleaningConfig,
    pub time_col_index: usize,
    #[serde(default)]
    pub date_col_index: Option<usize>,
    #[serde(default = "default_auto")]
    pub time_format: String,
    #[serde(default)]
    pub timezone_offset_s: i64,
    #[serde(default)]
    pub origin_unix_s: Option<f64>,
    #[serde(default)]
    pub time_offset_s: f64,
    pub columns: Vec<ExternalColumnSpec>,
}

fn default_auto() -> String {
    "auto".to_string()
}

#[derive(Debug, Clone)]
pub struct LoadedExternalColumn {
    pub key: String,
    pub name: String,
    pub unit: String,
    pub raw_times: Vec<f64>,
    pub values: Vec<f64>,
    pub failed_count: u64,
}

#[derive(Debug, Clone)]
pub struct LoadedExternalSource {
    pub source_id: String,
    pub file_path: String,
    pub file_sha256: String,
    pub sheet_name: Option<String>,
    pub total_rows: u64,
    pub parsed_rows: u64,
    pub failed_time_rows: u64,
    pub is_relative: bool,
    pub origin_unix_s: Option<f64>,
    pub time_offset_s: f64,
    pub columns: Vec<LoadedExternalColumn>,
}

pub fn load_external_table_impl(
    spec: &ExternalLoadSpec,
    session_abs_origin_s: Option<f64>,
    session_raw_t_min: Option<f64>,
) -> Result<LoadedExternalSource, CoreError> {
    if spec.columns.is_empty() {
        return Err(CoreError::bad_config("外部数据导入至少需要选择 1 个数值列"));
    }
    let path = Path::new(&spec.path);
    if !path.is_file() {
        return Err(CoreError::blf_open(format!("找不到外部数据文件：{}", path.display())));
    }
    let raw_bytes = std::fs::read(path)
        .map_err(|e| CoreError::blf_open(format!("读取外部数据文件失败：{e}")))?;
    let file_sha256 = sha256_hex(&raw_bytes);
    let data_start = spec.data_start_row.unwrap_or(spec.header_row + 1);
    let ext = path
        .extension()
        .and_then(|s| s.to_str())
        .unwrap_or("")
        .to_lowercase();

    let mut cols_out: Vec<LoadedExternalColumn> = spec
        .columns
        .iter()
        .map(|c| LoadedExternalColumn {
            key: c.key.clone(),
            name: c.name.clone(),
            unit: c.unit.clone(),
            raw_times: Vec::new(),
            values: Vec::new(),
            failed_count: 0,
        })
        .collect();

    let mut total_rows: u64 = 0;
    let mut parsed_rows: u64 = 0;
    let mut failed_time_rows: u64 = 0;
    let mut failed_time_samples: Vec<String> = Vec::new();
    let mut time_col_header: Option<String> = None;
    let mut detected_kind: Option<ParsedTimeKind> = None;
    let mut selected_sheet: Option<String> = None;

    let mut process_row = |row_idx: usize, row: Vec<String>, d1904: bool| {
        if row_idx == spec.header_row {
            time_col_header = row
                .get(spec.time_col_index)
                .map(|s| clean_cell(s, &spec.cleaning).trim().to_string())
                .filter(|s| !s.is_empty());
        }
        if row_idx < data_start {
            return;
        }
        if is_comment_or_empty_row(&row, &spec.cleaning) {
            return;
        }
        total_rows += 1;
        let t_raw = row.get(spec.time_col_index).map(|s| s.as_str()).unwrap_or("");
        let d_raw = spec
            .date_col_index
            .and_then(|di| row.get(di).map(|s| s.as_str()));
        let Some((ts, kind)) = parse_timestamp_cell(
            t_raw,
            d_raw,
            &spec.time_format,
            d1904,
            spec.timezone_offset_s,
            &spec.cleaning,
        ) else {
            failed_time_rows += 1;
            if failed_time_samples.len() < 3 {
                let t_clean = clean_cell(t_raw, &spec.cleaning);
                let sample = match d_raw {
                    Some(d) => {
                        let d_clean = clean_cell(d, &spec.cleaning);
                        if d_clean.is_empty() {
                            t_clean
                        } else {
                            format!("{d_clean} {t_clean}")
                        }
                    }
                    None => t_clean,
                };
                let sample = sample.trim().to_string();
                let sample = if sample.chars().count() > 80 {
                    format!("{}…", sample.chars().take(80).collect::<String>())
                } else {
                    sample
                };
                failed_time_samples.push(sample);
            }
            return;
        };
        if detected_kind.is_none() {
            detected_kind = Some(kind);
        }
        parsed_rows += 1;
        for (c_spec, c_out) in spec.columns.iter().zip(cols_out.iter_mut()) {
            let raw_v = row.get(c_spec.index).map(|s| s.as_str()).unwrap_or("");
            let cleaned_v = clean_cell(raw_v, &spec.cleaning);
            if cleaned_v.is_empty() {
                c_out.failed_count += 1;
                continue;
            }
            match cleaned_v.parse::<f64>() {
                Ok(v) if v.is_finite() => {
                    c_out.raw_times.push(ts);
                    c_out.values.push(v);
                }
                _ => {
                    c_out.failed_count += 1;
                }
            }
        }
    };

    if ext == "xlsx" {
        let mut zip = SimpleZip::open(path)?;
        let (sheet_infos, date1904) = parse_workbook_sheets(&mut zip)?;
        let shared = match zip.read_entry("xl/sharedStrings.xml")? {
            Some(b) => parse_shared_strings(&String::from_utf8_lossy(&b)),
            None => Vec::new(),
        };
        let target_sheet = if let Some(req) = spec.sheet_name.as_deref().filter(|s| !s.is_empty()) {
            sheet_infos
                .iter()
                .find(|s| s.name == req)
                .cloned()
                .ok_or_else(|| CoreError::bad_config(format!("工作簿中不存在工作表：{req}")))?
        } else {
            sheet_infos[0].clone()
        };
        selected_sheet = Some(target_sheet.name.clone());
        let sbytes = zip
            .read_entry(&target_sheet.target)?
            .ok_or_else(|| CoreError::bad_config("无法读取工作表 XML"))?;
        let sxml = String::from_utf8_lossy(&sbytes);
        let mut r_idx = 0usize;
        stream_xlsx_sheet_rows(&sxml, &shared, |row| {
            process_row(r_idx, row, date1904);
            r_idx += 1;
            true
        });
    } else if ext == "xls" {
        let sheets = crate::external_xls::read_xls_sheets(path)
            .map_err(|e| CoreError::blf_open(format!("读取外部数据文件失败：{e}")))?;
        let target = if let Some(req) = spec.sheet_name.as_deref().filter(|s| !s.is_empty()) {
            sheets
                .iter()
                .find(|(name, _)| name == req)
                .ok_or_else(|| CoreError::bad_config(format!("工作簿中不存在工作表：{req}")))?
        } else {
            &sheets[0]
        };
        selected_sheet = Some(target.0.clone());
        for (r_idx, row) in target.1.iter().enumerate() {
            process_row(r_idx, row.clone(), false);
        }
    } else {
        let (text, _enc, _bom) = decode_csv_bytes(&raw_bytes, &spec.encoding);
        let delim = if spec.delimiter == "auto" || spec.delimiter.is_empty() {
            detect_csv_delimiter(&text)
        } else {
            spec.delimiter.chars().next().unwrap_or(',')
        };
        for (r_idx, line) in text.lines().enumerate() {
            let row = split_csv_line(line, delim);
            process_row(r_idx, row, false);
        }
    }

    if parsed_rows == 0 {
        let sheet_desc = selected_sheet
            .as_deref()
            .map(|s| format!("工作表「{s}」"))
            .unwrap_or_else(|| "CSV（无工作表）".to_string());
        let col_desc = match time_col_header.as_deref() {
            Some(h) if !h.is_empty() => format!("{}「{h}」", spec.time_col_index),
            _ => spec.time_col_index.to_string(),
        };
        let date_desc = match spec.date_col_index {
            Some(di) => format!("，日期列 {di}"),
            None => String::new(),
        };
        let fmt_desc = if spec.time_format.starts_with("custom:") {
            format!("自定义 `{}`", spec.time_format)
        } else {
            format!("`{}`", spec.time_format)
        };
        let samples = if failed_time_samples.is_empty() {
            "（无）".to_string()
        } else {
            failed_time_samples
                .iter()
                .map(|s| format!("{s:?}"))
                .collect::<Vec<_>>()
                .join("、")
        };
        return Err(CoreError::bad_config(format!(
            "外部数据文件未解析出任何有效时间行：{sheet_desc}，时间列 {col_desc}{date_desc}，时间格式 {fmt_desc}，数据行成功 {parsed_rows} / 失败 {failed_time_rows} 行，失败时间样例：{samples}。请检查表头行、清洗规则或时间列格式"
        )));
    }

    let is_relative = matches!(detected_kind, Some(ParsedTimeKind::RelativeS));
    let mut min_raw_t = f64::INFINITY;
    for col in &cols_out {
        for &t in &col.raw_times {
            if t < min_raw_t {
                min_raw_t = t;
            }
        }
    }
    let ext_origin_unix = if !is_relative {
        Some(min_raw_t)
    } else {
        spec.origin_unix_s
    };

    // Convert raw timestamps into PlotSession's exact native `t_raw` coordinate frame
    // (before adding user manual `time_offset_s`):
    // - If session has wall clock (`abs_orig` & `raw_min`):
    //   an external absolute timestamp `t_unix` maps to `raw_min + (t_unix - abs_orig)`.
    // - If session has no wall clock:
    //   external absolute timestamps are zero-based at their own start (`t_unix - min_raw_t`).
    // - If external is relative:
    //   uses `origin_unix_s` if provided on a wall-clock session, else anchors at `raw_min` (or 0.0).
    let base_shift = match (is_relative, session_abs_origin_s, session_raw_t_min, spec.origin_unix_s) {
        (false, Some(sess_orig), Some(raw_min), _) => raw_min - sess_orig,
        (false, Some(sess_orig), None, _) => -sess_orig,
        (false, None, Some(raw_min), _) => raw_min - min_raw_t,
        (false, None, None, _) => -min_raw_t,
        (true, Some(sess_orig), Some(raw_min), Some(ext_orig)) => raw_min + (ext_orig - sess_orig),
        (true, Some(sess_orig), None, Some(ext_orig)) => ext_orig - sess_orig,
        (true, _, Some(raw_min), _) => raw_min,
        (true, _, None, _) => 0.0,
    };

    for col in &mut cols_out {
        for t in &mut col.raw_times {
            *t += base_shift;
        }
        // Sort by timestamp if slightly out of order
        if col.raw_times.windows(2).any(|w| w[1] < w[0]) {
            let mut pairs: Vec<(f64, f64)> = col
                .raw_times
                .iter()
                .copied()
                .zip(col.values.iter().copied())
                .collect();
            pairs.sort_by(|a, b| a.0.total_cmp(&b.0));
            col.raw_times = pairs.iter().map(|p| p.0).collect();
            col.values = pairs.iter().map(|p| p.1).collect();
        }
    }

    Ok(LoadedExternalSource {
        source_id: spec.source_id.clone(),
        file_path: path.to_string_lossy().to_string(),
        file_sha256,
        sheet_name: selected_sheet,
        total_rows,
        parsed_rows,
        failed_time_rows,
        is_relative,
        origin_unix_s: ext_origin_unix,
        time_offset_s: spec.time_offset_s,
        columns: cols_out,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use rust_xlsxwriter::Workbook;

    #[test]
    fn external_csv_messy_bom_comments_backticks_and_bad_values() {
        let tmp = tempfile::tempdir().unwrap();
        let p = tmp.path().join("bench.csv");
        let content = "\u{FEFF}# Lab Bench Log v1\n\n// Device: Chroma\n`Timestamp`,`PackVolt`,`PackCurr`\n`2026-01-01 00:00:00.000`,`400.5`,`10.0`\n`2026-01-01 00:00:01.000`,`401.2`,`bad_val`\n`2026-01-01 00:00:02.000`,`402.0`,`20.5`\n";
        std::fs::write(&p, content).unwrap();

        let insp = inspect_external_table_impl(&p, None, 50).unwrap();
        assert_eq!(insp.file_kind, "csv");
        assert!(insp.has_bom);
        assert_eq!(insp.suggested_header_row, 3);
        assert_eq!(insp.header_columns, vec!["Timestamp", "PackVolt", "PackCurr"]);
        assert!(!insp.time_candidates.is_empty());
        assert_eq!(insp.time_candidates[0].col_index, 0);
        assert!(!insp.time_candidates[0].is_relative);

        let spec = ExternalLoadSpec {
            source_id: "bench1".to_string(),
            path: p.to_string_lossy().to_string(),
            sheet_name: None,
            encoding: "auto".to_string(),
            delimiter: "auto".to_string(),
            header_row: 3,
            data_start_row: Some(4),
            cleaning: CleaningConfig::default(),
            time_col_index: 0,
            date_col_index: None,
            time_format: "iso".to_string(),
            timezone_offset_s: 0,
            origin_unix_s: None,
            time_offset_s: 0.0,
            columns: vec![
                ExternalColumnSpec { index: 1, key: "ext/bench1/PackVolt".to_string(), name: "PackVolt".to_string(), unit: "V".to_string() },
                ExternalColumnSpec { index: 2, key: "ext/bench1/PackCurr".to_string(), name: "PackCurr".to_string(), unit: "A".to_string() },
            ],
        };
        let loaded = load_external_table_impl(&spec, None, None).unwrap();
        assert_eq!(loaded.parsed_rows, 3);
        assert_eq!(loaded.columns[0].values, vec![400.5, 401.2, 402.0]);
        assert_eq!(loaded.columns[1].values, vec![10.0, 20.5]);
        assert_eq!(loaded.columns[1].failed_count, 1);
    }

    #[test]
    fn external_xlsx_multi_sheet_auto_selects_largest_sheet_and_excel_serial() {
        let tmp = tempfile::tempdir().unwrap();
        let p = tmp.path().join("multi.xlsx");
        let mut wb = Workbook::new();
        let s1 = wb.add_worksheet().set_name("Summary").unwrap();
        s1.write_string(0, 0, "Info").unwrap();
        s1.write_string(0, 1, "Value").unwrap();
        s1.write_string(1, 0, "Operator").unwrap();
        s1.write_string(1, 1, "Lab").unwrap();

        let s2 = wb.add_worksheet().set_name("ChannelData").unwrap();
        s2.write_string(0, 0, "DateTime").unwrap();
        s2.write_string(0, 1, "Temp").unwrap();
        // 46023.0 = 2026-01-01 00:00:00 in Excel 1900 serial
        for i in 0..10 {
            s2.write_number(i + 1, 0, 46023.0 + (i as f64) / 86400.0).unwrap();
            s2.write_number(i + 1, 1, 25.0 + i as f64).unwrap();
        }
        wb.save(&p).unwrap();

        let insp = inspect_external_table_impl(&p, None, 50).unwrap();
        assert_eq!(insp.file_kind, "xlsx");
        assert_eq!(insp.selected_sheet.as_deref(), Some("ChannelData"));
        assert_eq!(insp.sheets.len(), 2);
        assert!(!insp.time_candidates.is_empty());
        assert_eq!(insp.time_candidates[0].format, "excel_serial_1900");
    }

    #[test]
    fn external_csv_auto_time_format_accepts_small_relative_seconds() {
        let tmp = tempfile::tempdir().unwrap();
        let p = tmp.path().join("bench_rel.csv");
        std::fs::write(&p, "Time(s),Voltage\n0.000,4.00\n0.001,4.01\n0.002,4.02\n").unwrap();

        let spec = ExternalLoadSpec {
            source_id: "bench_auto".to_string(),
            path: p.to_string_lossy().to_string(),
            sheet_name: None,
            encoding: "auto".to_string(),
            delimiter: "auto".to_string(),
            header_row: 0,
            data_start_row: Some(1),
            cleaning: CleaningConfig::default(),
            time_col_index: 0,
            date_col_index: None,
            time_format: "auto".to_string(),
            timezone_offset_s: 0,
            origin_unix_s: None,
            time_offset_s: 0.0,
            columns: vec![
                ExternalColumnSpec { index: 1, key: "ext/bench_auto/Voltage".to_string(), name: "Voltage".to_string(), unit: "V".to_string() },
            ],
        };
        let loaded = load_external_table_impl(&spec, None, None).unwrap();
        assert_eq!(loaded.parsed_rows, 3);
        assert!(loaded.is_relative);
        assert_eq!(loaded.columns[0].values, vec![4.0, 4.01, 4.02]);
    }
}
