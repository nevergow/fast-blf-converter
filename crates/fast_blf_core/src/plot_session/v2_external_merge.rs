//! `PlotSession.load_external_merged_source` 的实现：把多段 CSV/XLSX 作为
//! 一个（显式确认过的）外部数据源载入会话，并记录断档（Gap）。
use std::sync::Arc;

use crate::error::CoreError;
use crate::external_merge::{load_external_merged_table_impl, ExternalMergedLoadSpec};
use crate::frame_cache::CacheMeta;

use super::computed_query::ComputedSignalData;
use super::v2_external::{recompute_session_time_bounds, materialize_external_column, ExternalSourceState};
use super::SessionInner;

impl SessionInner {
    pub(super) fn load_external_merged_source_impl(
        &self,
        spec_json: &str,
    ) -> Result<serde_json::Value, CoreError> {
        let spec: ExternalMergedLoadSpec = serde_json::from_str(spec_json)
            .map_err(|e| CoreError::bad_config(format!("外部数据合并配置 JSON 无效：{e}")))?;

        let (sess_abs_origin_s, sess_raw_t_min) = {
            let state = self.lock_state();
            if state.closed {
                return Err(CoreError::bad_config("会话已关闭"));
            }
            let has_data =
                state.meta.messages.iter().any(|m| m.frames > 0) || !state.computed.is_empty();
            let raw_min = if has_data && state.meta.t_min.is_finite() {
                Some(state.meta.t_min)
            } else {
                None
            };
            (
                state.meta.abs_min_micros.map(|us| us as f64 * 1e-6),
                raw_min,
            )
        };

        let merged = load_external_merged_table_impl(&spec, sess_abs_origin_s, sess_raw_t_min)?;
        let loaded = merged.loaded;
        let gaps = merged.gaps.clone();
        let offset_s = loaded.time_offset_s;

        let materialized: Vec<(Arc<ComputedSignalData>, u64)> = loaded
            .columns
            .iter()
            .map(|c| (materialize_external_column(c, offset_s), c.failed_count))
            .collect();

        let mut sig_summaries = Vec::with_capacity(materialized.len());
        {
            let mut state = self.lock_state();
            if state.closed {
                return Err(CoreError::bad_config("会话已关闭"));
            }
            if state.meta.abs_min_micros.is_none() {
                if let Some(orig_s) = loaded.origin_unix_s {
                    let mut updated: CacheMeta = (*state.meta).clone();
                    updated.abs_min_micros = Some((orig_s * 1e6).round() as i64);
                    state.meta = Arc::new(updated);
                }
            }
            // 同一 source_id 重新载入 / 合并覆盖时：旧键若在合并结果里仍存在，
            // 保留它的 active 状态（画布可见性），否则重载后曲线会莫名消失。
            let mut prev_active_keys: Vec<String> = Vec::new();
            if let Some(prev) = state.external_sources.remove(&loaded.source_id) {
                for col in &prev.columns {
                    if state.active.contains(&col.key) {
                        prev_active_keys.push(col.key.clone());
                    }
                    state.computed.remove(&col.key);
                    state.active.remove(&col.key);
                }
            }
            for (comp, failed_count) in &materialized {
                sig_summaries.push(serde_json::json!({
                    "key": comp.key,
                    "name": comp.name,
                    "unit": comp.unit.as_deref().unwrap_or(""),
                    "count": comp.stats.count,
                    "failed_count": failed_count,
                    "vmin": if comp.stats.count > 0 { Some(comp.stats.vmin) } else { None },
                    "vmax": if comp.stats.count > 0 { Some(comp.stats.vmax) } else { None },
                    "mean": if comp.stats.count > 0 { Some(comp.stats.mean) } else { None },
                }));
                state.computed.insert(comp.key.clone(), Arc::clone(comp));
            }
            state.external_sources.insert(
                loaded.source_id.clone(),
                ExternalSourceState {
                    source_id: loaded.source_id.clone(),
                    file_path: loaded.file_path.clone(),
                    file_sha256: loaded.file_sha256.clone(),
                    sheet_name: loaded.sheet_name.clone(),
                    is_relative: loaded.is_relative,
                    origin_unix_s: loaded.origin_unix_s,
                    time_offset_s: loaded.time_offset_s,
                    columns: loaded.columns,
                    gaps: gaps.clone(),
                },
            );
            for key in &prev_active_keys {
                if state.computed.contains_key(key) {
                    state.active.insert(key.clone());
                }
            }
            recompute_session_time_bounds(&mut state);
        }

        let segments: Vec<serde_json::Value> = merged
            .segments
            .iter()
            .map(|s| {
                serde_json::json!({
                    "source_id": s.source_id,
                    "file_path": s.file_path,
                    "parsed_rows": s.parsed_rows,
                    "failed_time_rows": s.failed_time_rows,
                    "start_s": s.start_s,
                    "end_s": s.end_s,
                })
            })
            .collect();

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
            "signals": sig_summaries,
            "gaps": gaps.iter().map(|(a, b)| serde_json::json!([a, b])).collect::<Vec<_>>(),
            "segments": segments,
        }))
    }
}
