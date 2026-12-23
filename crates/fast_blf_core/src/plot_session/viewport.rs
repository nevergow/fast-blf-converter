//! Scoped view materialization. An empty scope returns no active series.

use super::{catch_session_panic, perf_timing, time_axis::axis_to_pylist, PlotSession};
use perf_timing::{elapsed_ns, PerfTiming};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList};
use std::collections::BTreeSet;
use std::sync::Arc;

pub(super) fn includes_key(keys: Option<&BTreeSet<String>>, key: &str) -> bool {
    keys.is_none_or(|keys| keys.contains(key))
}

fn float_column<'py>(
    py: Python<'py>,
    values: &[f64],
    packed: bool,
) -> PyResult<Bound<'py, PyAny>> {
    if !packed {
        return Ok(PyList::new(py, values.iter().copied())?.into_any());
    }
    // Native-endian IEEE-754 bytes, including NaN and signed zero. Python
    // owns the immutable storage and can cast a memoryview without copying.
    let bytes = PyBytes::new_with(py, std::mem::size_of_val(values), |buffer| {
        for (chunk, value) in buffer.chunks_exact_mut(8).zip(values) {
            chunk.copy_from_slice(&value.to_ne_bytes());
        }
        Ok(())
    })?;
    Ok(bytes.into_any())
}

impl PlotSession {
    pub(super) fn view_for_keys<'py>(
        &self,
        py: Python<'py>,
        t0: f64,
        t1: f64,
        width_px: usize,
        keys: Option<BTreeSet<String>>,
        packed: bool,
    ) -> PyResult<Bound<'py, PyDict>> {
        let measure = perf_timing::enabled();
        let mut timing = measure.then(|| PerfTiming::new(true));
        let inner = Arc::clone(&self.inner);
        let (view, timing) = py.detach(move || {
            let view = catch_session_panic("view", || {
                inner.compute_view_measured(t0, t1, width_px, keys.as_ref(), timing.as_mut())
            })?;
            Ok::<_, PyErr>((view, timing))
        })?;
        let transfer_start = measure.then(std::time::Instant::now);
        let out = PyDict::new(py);
        out.set_item("t", float_column(py, &view.t, packed)?)?;
        if packed {
            out.set_item("_array_encoding", "f64-native")?;
        }
        let series = PyList::empty(py);
        for item in &view.series {
            let dict = PyDict::new(py);
            dict.set_item("key", &item.key)?;
            if let Some(&idx) = self.inner.catalog_by_key.get(&item.key) {
                dict.set_item("frame_id", self.inner.catalog[idx].frame_id)?;
            }
            dict.set_item("min", float_column(py, &item.min, packed)?)?;
            dict.set_item("max", float_column(py, &item.max, packed)?)?;
            dict.set_item("mean", float_column(py, &item.mean, packed)?)?;
            if let Some((t, v)) = item.left {
                dict.set_item("left", PyList::new(py, [t, v])?)?;
            }
            if let Some((t, v)) = item.right {
                dict.set_item("right", PyList::new(py, [t, v])?)?;
            }
            if !item.gaps.is_empty() {
                let gaps = PyList::empty(py);
                for &(a, b) in &item.gaps {
                    gaps.append(PyList::new(py, [a, b])?)?;
                }
                dict.set_item("gaps", gaps)?;
            }
            series.append(dict)?;
        }
        out.set_item("series", series)?;
        out.set_item("truncated", view.truncated)?;
        out.set_item("t_min_str", view.t_min_str.as_deref())?;
        out.set_item("t_max_str", view.t_max_str.as_deref())?;
        out.set_item("t_axis", axis_to_pylist(py, &view.t_axis)?)?;
        let transfer_ns = transfer_start.map(elapsed_ns);
        if let (Some(timing), Some(transfer_ns)) = (timing.as_ref(), transfer_ns) {
            let perf = PyDict::new(py);
            perf.set_item("rust_query", timing.rust_query_ns())?;
            perf.set_item("pyo3_transfer", transfer_ns)?;
            out.set_item("_perf_ns", perf)?;
        }
        Ok(out)
    }
}
