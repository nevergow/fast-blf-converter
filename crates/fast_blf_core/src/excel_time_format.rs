//! Excel 风格「自定义时间格式」→ chrono 格式转换与解析。
//!
//! 支持的记号（与 Excel 自定义数字格式的习惯一致，大小写敏感）：
//! - `yyyy` / `yy`：4 位 / 2 位年份
//! - `MM`（大写 M）：月份；`dd`：日
//! - `HH`：小时（24 小时制）；`mm`（小写 m）：分钟（紧跟小时或后接冒号时），否则按月份处理
//! - `ss`：秒；`.f` / `.fff`：小数秒（1~9 位 f）
//! - `"文本"`：字面量；`\x`：转义单个字面量
//!
//! 例：`yyyy/MM/dd HH:mm:ss.f"s"` 与 `2026/11/24 18:52:33.0`（末尾 `s` 已由清洗剥离）。

use chrono::{NaiveDate, NaiveDateTime, TimeZone, Utc};

/// 编译后的自定义时间格式。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ExcelTimePattern {
    pub chrono_format: String,
    pub has_date: bool,
}

fn push_literal(out: &mut String, ch: char) {
    if ch == '%' {
        out.push_str("%%");
    } else {
        out.push(ch);
    }
}

/// 把 Excel 风格的自定义时间格式编译成 chrono 格式字符串。
pub fn compile_excel_pattern(pattern: &str) -> Result<ExcelTimePattern, String> {
    if pattern.trim().is_empty() {
        return Err("自定义时间格式不能为空".to_string());
    }
    let chars: Vec<char> = pattern.chars().collect();
    let mut out = String::new();
    let mut i = 0usize;
    let mut has_date = false;
    let mut has_time = false;
    let mut has_any_token = false;
    // 上一个时间/日期记号（用于消歧小写 m 是月还是分钟）：'h' 表示刚出现小时。
    let mut last_token: Option<char> = None;
    while i < chars.len() {
        let ch = chars[i];
        if ch == '"' {
            i += 1;
            let mut closed = false;
            while i < chars.len() {
                if chars[i] == '"' {
                    closed = true;
                    i += 1;
                    break;
                }
                push_literal(&mut out, chars[i]);
                i += 1;
            }
            if !closed {
                return Err("自定义时间格式中的引号未闭合".to_string());
            }
            continue;
        }
        if ch == '\\' {
            i += 1;
            if i >= chars.len() {
                return Err("自定义时间格式不能以反斜杠结尾".to_string());
            }
            push_literal(&mut out, chars[i]);
            i += 1;
            continue;
        }
        if ch == '.' && matches!(chars.get(i + 1), Some(c) if c.eq_ignore_ascii_case(&'f')) {
            i += 1;
            let mut n = 0usize;
            while i + n < chars.len() && chars[i + n].eq_ignore_ascii_case(&'f') {
                n += 1;
            }
            if n > 9 {
                return Err("自定义时间格式的小数秒最多 9 位 f".to_string());
            }
            // chrono 的 %.f 同时接受 0.0 / .123 / 省略小数三种输入。
            out.push_str("%.f");
            has_time = true;
            has_any_token = true;
            i += n;
            continue;
        }
        let lower = ch.to_ascii_lowercase();
        if matches!(lower, 'y' | 'm' | 'd' | 'h' | 's' | 'f') {
            let mut n = 0usize;
            while i + n < chars.len() && chars[i + n].to_ascii_lowercase() == lower {
                n += 1;
            }
            match lower {
                'y' => {
                    out.push_str(if n == 2 { "%y" } else { "%Y" });
                    has_date = true;
                    has_any_token = true;
                    last_token = Some('y');
                }
                'd' => {
                    out.push_str("%d");
                    has_date = true;
                    has_any_token = true;
                    last_token = Some('d');
                }
                'h' => {
                    out.push_str("%H");
                    has_time = true;
                    has_any_token = true;
                    last_token = Some('h');
                }
                's' => {
                    out.push_str("%S");
                    has_time = true;
                    has_any_token = true;
                    last_token = Some('s');
                }
                'm' => {
                    let as_minute = ch.is_ascii_lowercase()
                        && (last_token == Some('h') || chars.get(i + n) == Some(&':'));
                    if as_minute {
                        out.push_str("%M");
                        has_time = true;
                        last_token = Some('m');
                    } else {
                        out.push_str("%m");
                        has_date = true;
                        last_token = Some('M');
                    }
                    has_any_token = true;
                }
                'f' => {
                    return Err("自定义时间格式中的 f 应写成 .f / .fff（带小数点）".to_string());
                }
                _ => unreachable!(),
            }
            i += n;
            continue;
        }
        push_literal(&mut out, ch);
        i += 1;
    }
    if !has_any_token {
        return Err("自定义时间格式中没有可识别的日期/时间记号（如 yyyy MM dd HH mm ss）".to_string());
    }
    if !has_date {
        return Err("自定义时间格式缺少日期部分（如 yyyy/MM/dd）".to_string());
    }
    let _ = has_time;
    Ok(ExcelTimePattern {
        chrono_format: out,
        has_date,
    })
}

fn parse_with_chrono_format(text: &str, format: &str) -> Option<f64> {
    if let Ok(ndt) = NaiveDateTime::parse_from_str(text, format) {
        let dt = Utc.from_utc_datetime(&ndt);
        return Some(dt.timestamp() as f64 + dt.timestamp_subsec_nanos() as f64 * 1e-9);
    }
    if let Ok(nd) = NaiveDate::parse_from_str(text, format) {
        if let Some(ndt) = nd.and_hms_opt(0, 0, 0) {
            return Some(Utc.from_utc_datetime(&ndt).timestamp() as f64);
        }
    }
    None
}

/// 常见预设 `yyyy/MM/dd HH:mm:ss.f"s"` 里的 `"s"` 是单位字面量；开启「剥离时间末尾单位」
/// 清洗后，时间字符串末尾的 `s` 已经不在，因此额外提供一个去掉末尾单位字面量的匹配变体。
fn stripped_unit_literal(format: &str) -> Option<&str> {
    for suffix in ["seconds", "second", "secs", "sec", "s"] {
        if let Some(head) = format.strip_suffix(suffix) {
            if head.chars().last().is_some_and(|c| c.is_ascii_digit() || c == 'f') {
                return Some(head);
            }
        }
    }
    None
}

/// 用 Excel 风格自定义格式解析一个清洗后的时间字符串，返回 UTC Unix 秒。
/// 解析失败（格式非法 / 不匹配）返回 None。
pub fn parse_excel_datetime(value: &str, pattern: &str) -> Option<f64> {
    let compiled = compile_excel_pattern(pattern).ok()?;
    if !compiled.has_date {
        return None;
    }
    let text = value.trim();
    if text.is_empty() {
        return None;
    }
    if let Some(v) = parse_with_chrono_format(text, &compiled.chrono_format) {
        return Some(v);
    }
    if let Some(stripped) = stripped_unit_literal(&compiled.chrono_format) {
        if let Some(v) = parse_with_chrono_format(text, stripped) {
            return Some(v);
        }
    }
    None
}

/// 返回自定义格式的人类可读错误（用于预览面板提示）。
pub fn validate_excel_pattern(pattern: &str) -> Option<String> {
    compile_excel_pattern(pattern).err()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn converts_presets_to_chrono() {
        assert_eq!(
            compile_excel_pattern("yyyy/MM/dd HH:mm:ss.f\"s\"").unwrap().chrono_format,
            "%Y/%m/%d %H:%M:%S%.fs"
        );
        assert_eq!(
            compile_excel_pattern("yyyy-MM-dd HH:mm:ss.fff").unwrap().chrono_format,
            "%Y-%m-%d %H:%M:%S%.f"
        );
        assert_eq!(
            compile_excel_pattern("yyyy/MM/dd HH:mm:ss").unwrap().chrono_format,
            "%Y/%m/%d %H:%M:%S"
        );
    }

    #[test]
    fn parses_excel_like_patterns() {
        let v = parse_excel_datetime("2026/11/24 18:52:33.0", "yyyy/MM/dd HH:mm:ss.f\"s\"").unwrap();
        let raw = parse_excel_datetime("2026/11/24 18:52:33.0s", "yyyy/MM/dd HH:mm:ss.f\"s\"").unwrap();
        assert!((v - raw).abs() < 1e-9);
        let expected = chrono::NaiveDate::from_ymd_opt(2026, 11, 24)
            .unwrap()
            .and_hms_opt(18, 52, 33)
            .unwrap()
            .and_utc()
            .timestamp() as f64;
        assert!((v - expected).abs() < 1e-9);
        let v3 = parse_excel_datetime("2026-11-24 18:52:33.250", "yyyy-MM-dd HH:mm:ss.fff").unwrap();
        assert!((v3 - expected - 0.25).abs() < 1e-6);
        let v2 = parse_excel_datetime("2026/11/24 18:52:33", "yyyy/MM/dd HH:mm:ss").unwrap();
        assert!((v2 - expected).abs() < 1e-9);
        assert!(parse_excel_datetime("2026-11-24 18:52:33", "yyyy/MM/dd HH:mm:ss").is_none());
        assert!(parse_excel_datetime("2026/11/24 18:52:33.0", "yyyy/MM/dd HH:mm:ss").is_none());
    }

    #[test]
    fn supports_lowercase_month_and_escaping() {
        let v = parse_excel_datetime("2026-11-24T18:52:33", "yyyy-mm-dd\"T\"HH:mm:ss").unwrap();
        let expected = chrono::NaiveDate::from_ymd_opt(2026, 11, 24)
            .unwrap()
            .and_hms_opt(18, 52, 33)
            .unwrap()
            .and_utc()
            .timestamp() as f64;
        assert!((v - expected).abs() < 1e-9);
        assert!(compile_excel_pattern("").is_err());
        assert!(compile_excel_pattern("\"abc\"").is_err());
        assert!(compile_excel_pattern("HH:mm:ss").is_err());
        assert!(compile_excel_pattern("yyyy-MM-dd HH:mm:ss.ffffffffff").is_err());
        assert!(compile_excel_pattern("yyyy-MM-dd HH:mm:ss.fff\"unclosed").is_err());
    }
}

