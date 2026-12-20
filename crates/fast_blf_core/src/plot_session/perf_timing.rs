//! Opt-in wall-clock timings for native view queries and Python materialization.
//!
//! `rust_query` begins after pyramid preparation and the state snapshot, and ends
//! after native view assembly but before diagnostics and cache housekeeping. It
//! includes query file I/O. `pyo3_transfer` is measured around materialization of
//! the returned view through `t_axis`; it excludes diagnostic dictionary insertion,
//! detach/GIL acquisition, queue waits, and Python work outside that block.

use std::sync::OnceLock;
use std::time::Instant;

static ENABLED: OnceLock<bool> = OnceLock::new();

pub(super) fn enabled() -> bool {
    *ENABLED.get_or_init(|| std::env::var("FBLF_PLOT_PERF").is_ok_and(|value| value == "1"))
}

#[derive(Default)]
pub(super) struct PerfTiming {
    enabled: bool,
    start: Option<Instant>,
    rust_query: u64,
}

impl PerfTiming {
    pub(super) fn new(enabled: bool) -> Self {
        Self {
            enabled,
            ..Self::default()
        }
    }

    pub(super) fn begin_query(&mut self) {
        if self.enabled {
            self.start = Some(Instant::now());
        }
    }

    pub(super) fn finish_query(&mut self) {
        self.rust_query = self
            .start
            .take()
            .map(|start| start.elapsed().as_nanos().min(u64::MAX as u128) as u64)
            .unwrap_or(0);
    }

    pub(super) fn rust_query_ns(&self) -> u64 {
        self.rust_query
    }
}

pub(super) fn elapsed_ns(start: Instant) -> u64 {
    start.elapsed().as_nanos().min(u64::MAX as u128) as u64
}

#[cfg(test)]
mod tests {
    use super::PerfTiming;

    #[test]
    fn disabled_measurement_never_starts_a_clock() {
        let mut timing = PerfTiming::new(false);
        timing.begin_query();
        timing.finish_query();
        assert!(timing.start.is_none());
        assert_eq!(timing.rust_query_ns(), 0);
    }

    #[test]
    fn enabled_measurement_and_no_query_state() {
        let mut no_query = PerfTiming::new(true);
        assert_eq!(no_query.rust_query_ns(), 0);

        no_query.begin_query();
        assert!(no_query.start.is_some());
        no_query.finish_query();
        assert!(no_query.start.is_none());
    }
}
