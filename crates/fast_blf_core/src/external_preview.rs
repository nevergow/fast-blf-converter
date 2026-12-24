//! 外部数据导入弹窗的「所见即所得」预览求值。
//!
//! 预览与真实导入共用 [`crate::external_table::clean_cell`] 与
//! [`crate::external_table::parse_timestamp_cell`]，从而保证：
//! 预览标绿的有效时间 ⇔ `load_external_source` 能解析出同样的时间行。

use serde::{Deserialize, Serialize};

use crate::external_table::{
    clean_cell, is_comment_or_empty_row, parse_timestamp_cell, CleaningConfig,
};

fn default_auto() -> String {
    "auto".to_string()
}

/// 弹窗当前设置（由 Python 侧构造为 JSON）。
#[derive(Debug, Clone, Deserialize)]
pub struct PreviewSpec {
    pub header_row: usize,
    #[serde(default)]
    pub data_start_row: Option<usize>,
    #[serde(default)]
    pub time_col_index: usize,
    #[serde(default)]
    pub date_col_index: Option<usize>,
    #[serde(default = "default_auto")]
    pub time_format: String,
    #[serde(default)]
    pub timezone_offset_s: i64,
    #[serde(default)]
    pub date1904: bool,
    #[serde(default)]
    pub cleaning: CleaningConfig,
    /// 实际勾选参与导入的数值列。`None` 为旧调用方的兼容行为（除时间/日期列外全部校验）。
    #[serde(default)]
    pub selected_columns: Option<Vec<usize>>,
}

#[derive(Debug, Clone, Serialize)]
pub struct PreviewCell {
    pub cleaned: String,
    /// `Some(true)` 有效时间 / `Some(false)` 解析失败 / `None` 非时间列。
    #[serde(skip_serializing_if = "Option::is_none")]
    pub time_ok: Option<bool>,
    /// `Some(true)` 可解析为有限数值 / `Some(false)` 数值解析失败 / `None` 空值或时间列。
    #[serde(skip_serializing_if = "Option::is_none")]
    pub value_ok: Option<bool>,
}

#[derive(Debug, Clone, Serialize)]
pub struct PreviewRow {
    pub index: usize,
    /// `header` | `before` | `skip` | `data`
    pub kind: &'static str,
    pub cells: Vec<PreviewCell>,
}

#[derive(Debug, Clone, Serialize)]
pub struct PreviewEval {
    pub rows: Vec<PreviewRow>,
    /// 前 N 行预览中按真实导入流程成功解析时间的行数。
    pub ok_time: usize,
    /// 数据行中时间解析失败的行数。
    pub fail_time: usize,
    /// 选中数值列中非空但无法转换为有限数值的单元格数。
    pub fail_values: usize,
    /// 数据行数（与真实导入一致：`row >= data_start_row` 且不是备注/空行）。
    pub data_rows: usize,
    /// 自定义时间格式的编译错误（无错误时省略）。
    #[serde(skip_serializing_if = "Option::is_none")]
    pub format_error: Option<String>,
}

/// 与 `load_external_table_impl` 相同的行分类 / 清洗 / 时间解析口径。
pub fn evaluate_preview_rows(rows: &[Vec<String>], spec: &PreviewSpec) -> PreviewEval {
    let data_start = spec.data_start_row.unwrap_or(spec.header_row + 1);
    let mut format_error = None;
    if let Some(pattern) = spec.time_format.strip_prefix("custom:") {
        if let Some(err) = crate::excel_time_format::validate_excel_pattern(pattern) {
            format_error = Some(err);
        }
    }

    let mut out_rows = Vec::with_capacity(rows.len());
    let mut ok_time = 0usize;
    let mut fail_time = 0usize;
    let mut fail_values = 0usize;
    let mut data_rows = 0usize;
    for (r_idx, row) in rows.iter().enumerate() {
        let kind = if r_idx == spec.header_row {
            "header"
        } else if r_idx < data_start {
            "before"
        } else if is_comment_or_empty_row(row, &spec.cleaning) {
            "skip"
        } else {
            "data"
        };
        let t_raw = row
            .get(spec.time_col_index)
            .map(|s| s.as_str())
            .unwrap_or("");
        let d_raw = spec
            .date_col_index
            .and_then(|di| row.get(di).map(|s| s.as_str()));
        let parsed = if kind == "data" {
            data_rows += 1;
            let p = parse_timestamp_cell(
                t_raw,
                d_raw,
                &spec.time_format,
                spec.date1904,
                spec.timezone_offset_s,
                &spec.cleaning,
            );
            if p.is_some() {
                ok_time += 1;
            } else {
                fail_time += 1;
            }
            Some(p.is_some())
        } else {
            None
        };
        let mut cells = Vec::with_capacity(row.len());
        for (c_idx, raw) in row.iter().enumerate() {
            let cleaned = clean_cell(raw, &spec.cleaning);
            let is_time_col = c_idx == spec.time_col_index;
            let is_date_col = spec.date_col_index == Some(c_idx);
            let mut cell = PreviewCell {
                cleaned,
                time_ok: None,
                value_ok: None,
            };
            if let Some(ok) = parsed {
                if is_time_col || is_date_col {
                    cell.time_ok = Some(ok);
                } else if spec
                    .selected_columns
                    .as_ref()
                    .map(|cols| cols.contains(&c_idx))
                    .unwrap_or(true)
                    && !cell.cleaned.is_empty()
                {
                    let finite = cell
                        .cleaned
                        .parse::<f64>()
                        .map(|v| v.is_finite())
                        .unwrap_or(false);
                    cell.value_ok = Some(finite);
                    if !finite {
                        fail_values += 1;
                    }
                }
            }
            cells.push(cell);
        }
        out_rows.push(PreviewRow {
            index: r_idx,
            kind,
            cells,
        });
    }
    PreviewEval {
        rows: out_rows,
        ok_time,
        fail_time,
        fail_values,
        data_rows,
        format_error,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn rows() -> Vec<Vec<String>> {
        vec![
            vec!["时间".into(), "转速".into(), "备注列".into()],
            vec!["2026/11/24 18:52:33.0s".into(), "1200".into(), "5".into()],
            vec!["2026/11/24 18:52:34.0s".into(), "bad".into(), "".into()],
            vec!["".into(), "".into(), "".into()],
            vec!["# 备注".into(), "x".into(), "y".into()],
        ]
    }

    fn spec(fmt: &str) -> PreviewSpec {
        PreviewSpec {
            header_row: 0,
            data_start_row: None,
            time_col_index: 0,
            date_col_index: None,
            time_format: fmt.to_string(),
            timezone_offset_s: 0,
            date1904: false,
            cleaning: CleaningConfig::default(),
            selected_columns: None,
        }
    }

    #[test]
    fn preview_auto_accepts_trailing_second_suffix() {
        let ev = evaluate_preview_rows(&rows(), &spec("auto"));
        assert_eq!(ev.ok_time, 2);
        assert_eq!(ev.fail_time, 0);
        assert_eq!(ev.fail_values, 1);
        assert_eq!(ev.data_rows, 2);
        assert_eq!(ev.rows[1].cells[0].time_ok, Some(true));
        assert_eq!(ev.rows[1].cells[1].value_ok, Some(true));
        assert_eq!(ev.rows[2].cells[1].value_ok, Some(false));
        assert_eq!(ev.rows[3].kind, "skip");
    }

    #[test]
    fn preview_custom_format_matches_real_parser() {
        let ev = evaluate_preview_rows(
            &rows(),
            &spec("custom:yyyy/MM/dd HH:mm:ss.f\"s\""),
        );
        assert_eq!(ev.ok_time, 2);
        assert!(ev.format_error.is_none());
        let bad = evaluate_preview_rows(&rows(), &spec("custom:yyyy-MM-dd HH:mm:ss.fff"));
        assert_eq!(bad.ok_time, 0);
        assert_eq!(bad.fail_time, 2);
    }

    #[test]
    fn preview_suffix_cleaning_can_be_disabled() {
        let mut s = spec("auto");
        s.cleaning.strip_time_suffix = false;
        let ev = evaluate_preview_rows(&rows(), &s);
        assert_eq!(ev.ok_time, 0);
        assert_eq!(ev.fail_time, 2);
    }

    #[test]
    fn preview_does_not_misparse_text_suffix_columns() {
        let r = vec![
            vec!["t".into(), "状态".into()],
            vec!["2026-11-24 18:52:33".into(), "status".into()],
        ];
        let ev = evaluate_preview_rows(&r, &spec("auto"));
        assert_eq!(ev.ok_time, 1);
        assert_eq!(ev.rows[1].cells[1].cleaned, "status");
        assert_eq!(ev.rows[1].cells[1].value_ok, Some(false));
    }

    #[test]
    fn preview_only_validates_selected_value_columns() {
        let mut s = spec("auto");
        s.selected_columns = Some(vec![1]);
        let ev = evaluate_preview_rows(&rows(), &s);
        assert_eq!(ev.fail_values, 1);
        assert_eq!(ev.rows[1].cells[1].value_ok, Some(true));
        assert_eq!(ev.rows[2].cells[1].value_ok, Some(false));
        // 未选中的备注列保持中性，不参与异常值计数。
        assert_eq!(ev.rows[1].cells[2].value_ok, None);
        // 时间列始终给出 time_ok，不参与数值计数。
        assert_eq!(ev.rows[1].cells[0].time_ok, Some(true));
    }

    #[test]
    fn preview_unselected_text_and_duration_columns_stay_neutral() {
        let r = vec![
            vec!["t".into(), "工步类型".into(), "时长".into(), "转速".into()],
            vec![
                "2026-11-24 18:52:33".into(),
                "CCCV".into(),
                "00:01:30".into(),
                "1200".into(),
            ],
        ];
        let mut s = spec("auto");
        s.selected_columns = Some(vec![3]);
        let ev = evaluate_preview_rows(&r, &s);
        assert_eq!(ev.ok_time, 1);
        assert_eq!(ev.fail_time, 0);
        assert_eq!(ev.fail_values, 0);
        assert_eq!(ev.rows[1].cells[1].value_ok, None);
        assert_eq!(ev.rows[1].cells[2].value_ok, None);
        assert_eq!(ev.rows[1].cells[3].value_ok, Some(true));
    }

    #[test]
    fn preview_without_selected_columns_keeps_legacy_behavior() {
        let ev = evaluate_preview_rows(&rows(), &spec("auto"));
        assert_eq!(ev.rows[1].cells[1].value_ok, Some(true));
        assert_eq!(ev.rows[2].cells[1].value_ok, Some(false));
        assert_eq!(ev.rows[1].cells[2].value_ok, Some(true));
        assert_eq!(ev.rows[2].cells[2].value_ok, None);
        assert_eq!(ev.rows[3].cells[2].value_ok, None);
    }
}
