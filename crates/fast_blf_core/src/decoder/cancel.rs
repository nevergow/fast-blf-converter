//! One-shot conversion cancellation shared by Python and Rust workers.

use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;

use pyo3::prelude::*;

use crate::error::CoreError;

/// Create a fresh token for each conversion; `cancel` may be called from another thread.
#[pyclass(frozen, module = "fast_blf_core")]
pub(crate) struct CancelToken {
    flag: Arc<AtomicBool>,
}

#[pymethods]
impl CancelToken {
    #[new]
    fn new() -> Self {
        Self {
            flag: Arc::new(AtomicBool::new(false)),
        }
    }

    /// Request cancellation without waiting for the conversion or a progress callback.
    fn cancel(&self) {
        self.flag.store(true, Ordering::Relaxed);
    }
}

impl CancelToken {
    pub(crate) fn flag(&self) -> Arc<AtomicBool> {
        Arc::clone(&self.flag)
    }
}

pub(crate) fn check_preparation(flag: &AtomicBool) -> Result<(), CoreError> {
    if flag.load(Ordering::Relaxed) {
        Err(CoreError::cancelled("已取消：用户在准备阶段取消了任务"))
    } else {
        Ok(())
    }
}
