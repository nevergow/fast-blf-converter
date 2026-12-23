//! 无活动 PlotSession 时的外部数据「预解析」入口。
//!
//! GUI 在「待配置」状态确认配方后，如果现有 BLF/DBC 尚未打开预览会话，
//! 可直接调用这里立即解析文件并拿到信号摘要，从而马上刷新卡片状态；
//! 之后的预览会话仍会按既有路径重新 `load_external_source` 装载真实数据。

use crate::error::CoreError;
use crate::external_table::{load_external_table_impl, ExternalLoadSpec};

/// 解析 `ExternalLoadSpec`（与 `PlotSession.load_external_source` 同一套底层实现），
/// 返回与 session 版结果同形状的 JSON（不含会话时间轴变换）。
pub fn load_external_source_standalone(
    spec_json: &str,
    session_abs_origin_s: Option<f64>,
    session_raw_t_min: Option<f64>,
) -> Result<serde_json::Value, CoreError> {
    let spec: ExternalLoadSpec = serde_json::from_str(spec_json)
        .map_err(|e| CoreError::bad_config(format!("外部数据加载配置 JSON 无效：{e}")))?;
    let loaded = load_external_table_impl(&spec, session_abs_origin_s, session_raw_t_min)?;
    let signals: Vec<serde_json::Value> = loaded
        .columns
        .iter()
        .map(|c| {
            let mut vmin = f64::INFINITY;
            let mut vmax = f64::NEG_INFINITY;
            let mut sum = 0.0f64;
            let mut n = 0usize;
            for v in &c.values {
                if v.is_finite() {
                    n += 1;
                    if *v < vmin {
                        vmin = *v;
                    }
                    if *v > vmax {
                        vmax = *v;
                    }
                    sum += *v;
                }
            }
            serde_json::json!({
                "key": c.key,
                "name": c.name,
                "unit": c.unit,
                "count": c.raw_times.len(),
                "failed_count": c.failed_count,
                "vmin": if n > 0 { Some(vmin) } else { None },
                "vmax": if n > 0 { Some(vmax) } else { None },
                "mean": if n > 0 { Some(sum / n as f64) } else { None },
            })
        })
        .collect();
    let (mut start_s, mut end_s) = (f64::INFINITY, f64::NEG_INFINITY);
    for c in &loaded.columns {
        if let (Some(&a), Some(&b)) = (c.raw_times.first(), c.raw_times.last()) {
            let (a, b) = if a <= b { (a, b) } else { (b, a) };
            start_s = start_s.min(a);
            end_s = end_s.max(b);
        }
    }
    let (start_s, end_s) = if start_s.is_finite() && end_s.is_finite() {
        (Some(start_s), Some(end_s))
    } else {
        (None, None)
    };
    Ok(serde_json::json!({
        "source_id": loaded.source_id,
        "file_path": loaded.file_path,
        "file_sha256": loaded.file_sha256,
        "sheet_name": loaded.sheet_name,
        "total_rows": loaded.total_rows,
        "parsed_rows": loaded.parsed_rows,
        "failed_time_rows": loaded.failed_time_rows,
        "is_relative": loaded.is_relative,
        "origin_unix_s": loaded.origin_unix_s,
        "time_offset_s": loaded.time_offset_s,
        "signals": signals,
        "start_s": start_s,
        "end_s": end_s,
    }))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::external_table::{CleaningConfig, ExternalColumnSpec};

    #[test]
    fn standalone_load_accepts_trailing_second_suffix() {
        let dir = std::env::temp_dir().join("fblf_external_standalone_test");
        let _ = std::fs::create_dir_all(&dir);
        let path = dir.join("suffix.csv");
        std::fs::write(
            &path,
            "时间,转速\n2026/11/24 18:52:33.0s,1200\n2026/11/24 18:52:34.0s,1300\n",
        )
        .unwrap();
        let spec = serde_json::json!({
            "source_id": "src1",
            "path": path.to_string_lossy(),
            "header_row": 0,
            "data_start_row": 1,
            "cleaning": CleaningConfig::default(),
            "time_col_index": 0,
            "time_format": "auto",
            "timezone_offset_s": 0,
            "columns": [ExternalColumnSpec { index: 1, key: "ext/src1/rpm".into(), name: "转速".into(), unit: "rpm".into() }],
        });
        let res = load_external_source_standalone(&spec.to_string(), None, None).unwrap();
        assert_eq!(res["parsed_rows"], 2);
        assert_eq!(res["signals"][0]["count"], 2);
        assert_eq!(res["signals"][0]["key"], "ext/src1/rpm");
    }
}
