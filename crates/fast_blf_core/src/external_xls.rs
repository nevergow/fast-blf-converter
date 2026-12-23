//! 旧版 BIFF `.xls` 工作簿只读解析（calamine）。
//!
//! 只负责把工作表转成与 `.xlsx` 相同的 `Vec<Vec<String>>` 单元格矩阵，
//! 之后的表头识别、时间清洗、配方加载全部复用 `external_table.rs` 的同一套逻辑。

use calamine::{open_workbook_auto, Data, Reader};
use std::path::Path;

/// 按工作簿顺序读取全部工作表：[`(sheet_name, rows)`]。
pub fn read_xls_sheets(path: &Path) -> Result<Vec<(String, Vec<Vec<String>>)>, String> {
    let mut workbook =
        open_workbook_auto(path).map_err(|e| format!("打开 .xls 工作簿失败：{e}"))?;
    let names = workbook.sheet_names();
    let mut out: Vec<(String, Vec<Vec<String>>)> = Vec::new();
    for name in names {
        let range = workbook
            .worksheet_range(&name)
            .map_err(|e| format!("读取 .xls 工作表「{name}」失败：{e}"))?;
        let rows: Vec<Vec<String>> = range
            .rows()
            .map(|row| row.iter().map(cell_text).collect())
            .collect();
        out.push((name, rows));
    }
    if out.is_empty() {
        return Err("工作簿中没有任何工作表".to_string());
    }
    Ok(out)
}

fn cell_text(cell: &Data) -> String {
    match cell {
        Data::Empty => String::new(),
        Data::String(s) => s.clone(),
        Data::Int(i) => i.to_string(),
        Data::Float(f) => format!("{f}"),
        Data::Bool(b) => {
            if *b {
                "TRUE".to_string()
            } else {
                "FALSE".to_string()
            }
        }
        // 与 `.xlsx` 管线一致：日期保持 Excel 序列号（自动识别 excel_serial_1900）。
        Data::DateTime(dt) => format!("{}", dt.as_f64()),
        Data::DateTimeIso(s) | Data::DurationIso(s) => s.clone(),
        Data::Error(_) => String::new(),
    }
}
