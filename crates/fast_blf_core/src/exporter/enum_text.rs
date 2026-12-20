//! Export-only DBC state text, resolved by the original table/signal identity.

use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::io::{Read, Seek, SeekFrom, Write};

use polars::prelude::*;

use super::{resample_linear_observed, ExportRuntime, WideNames};
use crate::decoder::{DecodePlan, TableKey, TableShards};
use crate::error::CoreError;

/// One signal's DBC `VAL_` map. Numeric columns always contain physical values.
#[derive(Debug, Clone)]
pub struct EnumLookup {
    pub factor: f64,
    pub offset: f64,
    pub entries: HashMap<i64, String>,
}

impl EnumLookup {
    /// Reverse the DBC scaling and look up the integral raw state.
    #[inline]
    pub fn lookup(&self, phys: f64) -> Option<&str> {
        if !phys.is_finite() {
            return None;
        }
        if !self.factor.is_finite() || self.factor == 0.0 {
            return None;
        }
        let raw_f = (phys - self.offset) / self.factor;
        if !raw_f.is_finite() {
            return None;
        }
        let raw_i = raw_f.round();
        if (raw_f - raw_i).abs() > 1e-3 {
            return None;
        }
        self.entries.get(&(raw_i as i64)).map(String::as_str)
    }
}

/// The full frame ID (including the extended flag) comes from the decode plan.
pub type EnumTables = HashMap<TableKey, HashMap<String, EnumLookup>>;

pub(crate) fn build_enum_tables(plan: &DecodePlan, enabled: bool) -> EnumTables {
    let mut tables = EnumTables::new();
    if enabled {
        for msg in plan.messages() {
            let signals: HashMap<_, _> = msg
                .signals
                .iter()
                .filter(|sig| !sig.enum_values.is_empty())
                .map(|sig| {
                    (
                        sig.name.clone(),
                        EnumLookup {
                            factor: sig.factor,
                            offset: sig.offset,
                            entries: sig.enum_values.iter().cloned().collect(),
                        },
                    )
                })
                .collect();
            if !signals.is_empty() {
                tables.insert(
                    TableKey {
                        channel: msg.channel,
                        message: msg.name.clone(),
                        frame_id: msg.frame_id,
                    },
                    signals,
                );
            }
        }
    }
    tables
}

fn table_lookups<'a>(runtime: &'a ExportRuntime, key: &TableKey) -> Option<&'a HashMap<String, EnumLookup>> {
    if runtime.decode_enum_text {
        runtime.enum_tables.get(key)
    } else {
        None
    }
}

/// Conservative extra bytes per grid row (StringView, scratch and owned label bytes).
pub(super) fn row_bytes(tables: &BTreeMap<TableKey, TableShards>, runtime: &ExportRuntime) -> u64 {
    if !runtime.decode_enum_text || runtime.enum_tables.is_empty() {
        return 0;
    }
    tables
        .iter()
        .filter_map(|(key, shards)| table_lookups(runtime, key).map(|map| (shards, map)))
        .flat_map(|(shards, map)| shards.signal_names.iter().filter_map(move |name| map.get(name)))
        .map(|lookup| 40 + lookup.entries.values().map(|s| s.len() as u64).max().unwrap_or(0))
        .fold(0, u64::saturating_add)
}

#[derive(Default)]
pub(super) struct EnumColumns<'a> {
    columns: HashMap<String, (String, &'a EnumLookup)>,
}

impl<'a> EnumColumns<'a> {
    /// Reserve every numeric name before generating text names, even if the
    /// numeric column is written later. Preserve the existing `_enum_text` fallback.
    fn plan<'n>(names: impl Iterator<Item = (&'n str, Option<&'a EnumLookup>)>) -> Self {
        let names: Vec<_> = names.collect();
        let mut used: BTreeSet<String> = names.iter().map(|(name, _)| name.to_string()).collect();
        used.insert("timestamp".into());
        let mut columns = HashMap::new();
        for (name, lookup) in names {
            let Some(lookup) = lookup else { continue };
            if name == "timestamp" {
                continue;
            }
            let mut text = format!("{name}_text");
            if used.contains(&text) {
                let fallback = format!("{name}_enum_text");
                text = fallback.clone();
                let mut i = 2;
                while used.contains(&text) {
                    text = format!("{fallback}_{i}");
                    i += 1;
                }
            }
            used.insert(text.clone());
            columns.insert(name.to_owned(), (text, lookup));
        }
        Self { columns }
    }

    pub(super) fn split(df: &DataFrame, key: &TableKey, runtime: &'a ExportRuntime) -> Self {
        let Some(lookups) = table_lookups(runtime, key) else {
            return Self::default();
        };
        Self::plan(df.columns().iter().map(|column| {
            let name = column.name().as_str();
            (name, lookups.get(name))
        }))
    }

    pub(super) fn wide(tables: &BTreeMap<TableKey, TableShards>, names: &WideNames, runtime: &'a ExportRuntime) -> Self {
        if !runtime.decode_enum_text || runtime.enum_tables.is_empty() {
            return Self::default();
        }
        Self::plan(tables.iter().flat_map(|(key, shards)| {
            let lookup = table_lookups(runtime, key);
            shards.signal_names.iter().zip(names.per_table.get(key).into_iter().flatten()).map(move |(signal, name)| {
                (name.as_str(), lookup.and_then(|by_signal| by_signal.get(signal)))
            })
        }))
    }

    pub(super) fn is_empty(&self) -> bool {
        self.columns.is_empty()
    }

    pub(super) fn contains(&self, name: &str) -> bool {
        self.columns.contains_key(name)
    }

    /// A nonzero mask byte disqualifies the text only; it does not alter the numeric cell.
    pub(super) fn push(&self, columns: &mut Vec<Column>, number: Column, mask: &[u8]) {
        let text = self.columns.get(number.name().as_str()).and_then(|(name, lookup)| {
            let values = number.f64().ok()?;
            let labels: Vec<_> = values.iter().enumerate().map(|(row, value)| {
                if mask.get(row).copied().unwrap_or(0) == 0 {
                    value.and_then(|v| lookup.lookup(v))
                } else {
                    None
                }
            }).collect();
            Some(Column::from(Series::new(name.as_str().into(), labels)))
        });
        columns.push(number);
        if let Some(text) = text {
            columns.push(text);
        }
    }

    pub(super) fn append(&self, df: DataFrame) -> Result<DataFrame, CoreError> {
        if self.is_empty() || df.height() == 0 {
            return Ok(df);
        }
        let mut columns = Vec::with_capacity(df.width() + self.columns.len());
        for number in df.columns() {
            self.push(&mut columns, number.clone(), &[]);
        }
        DataFrame::new_infer_height(columns)
            .map_err(|err| CoreError::export_failed(format!("附加状态文字枚举列失败：{err}")))
    }

    /// Use the numeric interpolation's own bracketing, not the resulting value
    /// alone: a code reached between distinct states is not evidence of that state.
    pub(super) fn linear(&self, name: &str, times: &[f64], values: &[f64], grid: &[f64], mask: &mut Vec<u8>) -> Vec<f64> {
        mask.clear();
        if !self.contains(name) {
            return super::resample_linear(times, values, grid);
        }
        let len = times.len().min(values.len());
        if len == 0 {
            return Vec::new();
        }
        mask.reserve(grid.len());
        resample_linear_observed(times, values, grid, |point, right| {
            let known = right > 0 && (point == times[right - 1]
                || (right < len && values[right - 1] == values[right]));
            mask.push(u8::from(!known));
        })
    }
}

pub(super) fn write_mask(writer: &mut impl Write, bytes: &[u8]) -> Result<(), CoreError> {
    writer.write_all(bytes)
        .map_err(|err| CoreError::export_failed(format!("写入重采样临时掩码文件失败：{err}")))
}

pub(super) fn read_mask(reader: &mut (impl Read + Seek), offset: u64, len: usize) -> Result<Vec<u8>, CoreError> {
    let mut bytes = vec![0; len];
    reader.seek(SeekFrom::Start(offset)).and_then(|_| reader.read_exact(&mut bytes))
        .map_err(|err| CoreError::export_failed(format!("读取重采样临时掩码文件失败：{err}")))?;
    Ok(bytes)
}

#[cfg(test)]
mod tests {
    use super::EnumLookup;
    use std::collections::HashMap;

    fn lookup(factor: f64, offset: f64, entries: &[(i64, &str)]) -> EnumLookup {
        EnumLookup {
            factor,
            offset,
            entries: entries.iter().map(|(raw, text)| (*raw, (*text).to_owned())).collect(),
        }
    }

    #[test]
    fn finite_nonzero_factor_keeps_scaling_offset_tolerance_and_negative_codes() {
        let table = lookup(0.5, 10.0, &[(-1, "Neg"), (0, "Zero"), (2, "Two")]);
        assert_eq!(table.lookup(9.5), Some("Neg"));
        assert_eq!(table.lookup(10.0), Some("Zero"));
        assert_eq!(table.lookup(11.0), Some("Two"));
        // Physical values within 1e-3 raw units still snap to the integral state.
        assert_eq!(table.lookup(10.0004), Some("Zero"));
        assert_eq!(table.lookup(10.0011), None);
        assert_eq!(table.lookup(10.5), None);
        assert_eq!(table.lookup(f64::NAN), None);
    }

    #[test]
    fn negative_finite_factor_is_inverted_for_lookup() {
        let table = lookup(-2.0, 4.0, &[(-1, "Neg"), (2, "Two")]);
        assert_eq!(table.lookup(0.0), Some("Two"));
        assert_eq!(table.lookup(6.0), Some("Neg"));
    }

    #[test]
    fn zero_or_non_finite_factor_never_guesses_a_state() {
        let entries = [(0, "Zero"), (1, "One")];
        for factor in [0.0, -0.0, f64::NAN, f64::INFINITY, f64::NEG_INFINITY] {
            let table = lookup(factor, 0.0, &entries);
            assert_eq!(table.lookup(0.0), None, "factor={factor}");
            assert_eq!(table.lookup(1.0), None, "factor={factor}");
        }
        let scaled = lookup(0.0, 10.0, &entries);
        assert_eq!(scaled.lookup(0.0), None);
        assert_eq!(scaled.lookup(10.0), None);
        assert_eq!(scaled.lookup(10.5), None);
    }

    #[test]
    fn missing_raw_code_stays_unresolved() {
        let mut entries = HashMap::new();
        entries.insert(0_i64, "Zero".to_owned());
        let table = EnumLookup { factor: 1.0, offset: 0.0, entries };
        assert_eq!(table.lookup(1.0), None);
    }
}
