//! PlotSession 时间轴坐标换算与绝对墙钟刻度格式化。

use chrono::DateTime;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

use crate::exporter::TimeFormat;
use crate::frame_cache::CacheMeta;

pub(super) fn to_raw_seconds(t: f64, raw_min: f64, format: TimeFormat) -> f64 {
    match format {
        TimeFormat::UnixS => t,
        TimeFormat::RelativeS | TimeFormat::RelativeMs | TimeFormat::Absolute => t + raw_min,
    }
}

pub(super) fn from_raw_seconds(raw_t: f64, raw_min: f64, format: TimeFormat) -> f64 {
    match format {
        TimeFormat::UnixS => raw_t,
        TimeFormat::RelativeS | TimeFormat::RelativeMs | TimeFormat::Absolute => raw_t - raw_min,
    }
}


/// `absolute` 口径下的一个时间刻度（与 `series_for_plot` 的 `t_axis` 同形）。
#[derive(Debug, Clone)]
pub(super) struct AxisTick {
    /// 相对秒（`absolute` 口径下 0 = 全局最早时间戳）。
    pub(super) t: f64,
    /// 该时刻的绝对墙钟字符串。
    pub(super) label: String,
}

/// `info()` / `view()` / HTML 报告共用的时间轴视图。
///
/// 非 `absolute` 口径只填 `t_min` / `t_max`；`absolute` 口径额外给出墙钟端点与刻度，
/// 保证三个出口（info / view / HTML）永远是同一套口径。
#[derive(Debug, Clone)]
pub(super) struct TimeInfo {
    pub(super) t_min: f64,
    pub(super) t_max: f64,
    pub(super) t_min_str: Option<String>,
    pub(super) t_max_str: Option<String>,
    pub(super) t_axis: Vec<AxisTick>,
}

impl TimeInfo {
    pub(super) fn from_meta(meta: &CacheMeta, format: TimeFormat) -> Self {
        let raw_min = if meta.t_min.is_finite() {
            meta.t_min
        } else {
            0.0
        };
        let raw_max = if meta.t_max.is_finite() {
            meta.t_max
        } else {
            raw_min
        };
        let (t_min, t_max) = match format {
            TimeFormat::UnixS => (raw_min, raw_max),
            TimeFormat::RelativeS | TimeFormat::RelativeMs | TimeFormat::Absolute => {
                (0.0, raw_max - raw_min)
            }
        };
        if format != TimeFormat::Absolute {
            return Self {
                t_min,
                t_max,
                t_min_str: None,
                t_max_str: None,
                t_axis: Vec::new(),
            };
        }

        // 优先用缓存扫描时按 `exporter::TimeTransform` 同一公式算出的头部墙钟
        // （`wall_us + round((raw - header_epoch) * 1e6)`）。只有文件头墙钟缺失
        // （例如历史夹具/损坏头）时才退回原始 epoch 微秒，仍保持“绝对时间可显示”，
        // 不改变无墙钟时 `unix_s` 的既有语义。
        let Some((abs_min, abs_max)) = absolute_micros_bounds(meta) else {
            return Self {
                t_min,
                t_max,
                t_min_str: None,
                t_max_str: None,
                t_axis: Vec::new(),
            };
        };
        Self {
            t_min,
            t_max,
            t_min_str: Some(format_wall_clock_micros(abs_min)),
            t_max_str: Some(format_wall_clock_micros(abs_max)),
            t_axis: build_time_axis(t_min, t_max, abs_min, abs_max),
        }
    }
}

fn finite_micros(seconds: f64) -> Option<i64> {
    if seconds.is_finite() {
        Some((seconds * 1_000_000.0).round() as i64)
    } else {
        None
    }
}

/// `absolute` 的端点微秒：优先取缓存里的 BLF 头部墙钟；头无效时退回原始 epoch。
fn absolute_micros_bounds(meta: &CacheMeta) -> Option<(i64, i64)> {
    let min = meta.abs_min_micros.or_else(|| finite_micros(meta.t_min))?;
    let max = meta
        .abs_max_micros
        .or_else(|| finite_micros(meta.t_max))
        .unwrap_or(min);
    Some((min, max.max(min)))
}

/// 10 个等间隔刻度（含首尾）：跨度 <2 秒给到微秒，否则到秒。
fn build_time_axis(t_min: f64, t_max: f64, abs_min: i64, abs_max: i64) -> Vec<AxisTick> {
    const TICKS: usize = 10;
    let span = t_max - t_min;
    let with_micros = span < 2.0;
    let mut axis = Vec::with_capacity(TICKS);
    for index in 0..TICKS {
        let frac = index as f64 / (TICKS - 1) as f64;
        let t = t_min + frac * span;
        // 首尾直接落到缓存里的两个墙钟端点，避免浮点换算让端点差 1 微秒。
        let micros = if index == 0 {
            abs_min
        } else if index + 1 == TICKS {
            abs_max
        } else {
            abs_min + ((t - t_min) * 1_000_000.0).round() as i64
        };
        let label = if with_micros {
            format_wall_clock_micros(micros)
        } else {
            format_wall_clock_seconds(micros)
        };
        axis.push(AxisTick { t, label });
    }
    axis
}

pub(super) fn axis_to_pylist<'py>(py: Python<'py>, axis: &[AxisTick]) -> PyResult<Bound<'py, PyList>> {
    let list = PyList::empty(py);
    for tick in axis {
        let item = PyDict::new(py);
        item.set_item("t", tick.t)?;
        item.set_item("label", &tick.label)?;
        list.append(item)?;
    }
    Ok(list)
}

pub(super) fn format_wall_clock_micros(micros: i64) -> String {
    let seconds = micros.div_euclid(1_000_000);
    let sub_micros = micros.rem_euclid(1_000_000);
    match DateTime::from_timestamp(seconds, (sub_micros * 1000) as u32) {
        Some(dt) => format!("{}.{:06}", dt.format("%Y-%m-%d %H:%M:%S"), sub_micros),
        None => String::new(),
    }
}

/// 秒级墙钟字符串（`absolute` 且时间跨度 ≥ 2 秒时使用）。
pub(super) fn format_wall_clock_seconds(micros: i64) -> String {
    let seconds = micros.div_euclid(1_000_000);
    match DateTime::from_timestamp(seconds, 0) {
        Some(dt) => dt.format("%Y-%m-%d %H:%M:%S").to_string(),
        None => String::new(),
    }
}

