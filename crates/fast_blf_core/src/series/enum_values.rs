//! Optional DBC state metadata for static preview; buckets still contain only numbers.

use pyo3::prelude::*;
use pyo3::types::PyDict;

use crate::decoder::SignalPlan;

#[derive(Debug, Clone)]
pub(crate) struct SeriesEnum {
    values: Vec<(i64, String)>,
    factor: f64,
    offset: f64,
}

impl SeriesEnum {
    pub(super) fn from_signal(signal: &SignalPlan) -> Option<Self> {
        (!signal.enum_values.is_empty()).then(|| Self {
            values: signal.enum_values.clone(),
            factor: signal.factor,
            offset: signal.offset,
        })
    }

    pub(crate) fn write_python(&self, py: Python<'_>, item: &Bound<'_, PyDict>) -> PyResult<()> {
        crate::set_enum_values(py, item, &self.values)?;
        item.set_item("factor", self.factor)?;
        item.set_item("offset", self.offset)
    }
}
