//! Progress sampling at ordered BLF merge boundaries, not at read or parse-ahead boundaries.

use std::time::Instant;

use crate::PROGRESS_THROTTLE;

const FIRST_MILESTONE: u64 = 64 * 1024;
const LAST_MILESTONE: u64 = FIRST_MILESTONE << 7;

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub(crate) enum Dispatch {
    Timed,
    /// Bypass the callback time gate without advancing the file count.
    Milestone,
}

pub(super) struct DecodeProgress {
    last_emit: Option<Instant>,
    milestones: Option<Milestones>,
}

struct Milestones {
    next: u64,
    last_frames: u64,
}

impl DecodeProgress {
    pub(super) fn new(milestones: bool) -> Self {
        Self {
            last_emit: None,
            milestones: milestones.then_some(Milestones {
                next: FIRST_MILESTONE,
                last_frames: 0,
            }),
        }
    }

    /// Empty merged chunks still carry byte progress and let the GUI request cancellation.
    pub(super) fn sample_chunk(
        &mut self,
        frames: u64,
        chunk_rows: u64,
        now: Instant,
    ) -> Option<Dispatch> {
        if chunk_rows != 0 {
            return self.sample(frames, now);
        }
        self.timed_due(now).then(|| {
            self.last_emit = Some(now);
            Dispatch::Timed
        })
    }

    fn timed_due(&self, now: Instant) -> bool {
        self.last_emit
            .is_none_or(|last| now.duration_since(last) >= PROGRESS_THROTTLE)
    }

    /// `frames` is the cumulative number of decoded rows merged in file order.
    fn sample(&mut self, frames: u64, now: Instant) -> Option<Dispatch> {
        let timed = self.timed_due(now);
        let mut dispatch = Dispatch::Timed;
        if let Some(milestones) = &mut self.milestones {
            if frames <= milestones.last_frames {
                return None;
            }
            if milestones.next <= LAST_MILESTONE && milestones.next <= frames {
                // A chunk crossing several thresholds is still just one real observation.
                while milestones.next <= LAST_MILESTONE && milestones.next <= frames {
                    milestones.next *= 2;
                }
                dispatch = Dispatch::Milestone;
            }
            if timed || dispatch == Dispatch::Milestone {
                milestones.last_frames = frames;
            }
        }
        if timed || dispatch == Dispatch::Milestone {
            self.last_emit = Some(now);
            Some(dispatch)
        } else {
            None
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{Progress, ProgressThrottle};
    use std::sync::atomic::Ordering;
    use std::time::Duration;

    #[test]
    fn fast_ordered_chunks_emit_real_counts_only_at_new_milestones() {
        let now = Instant::now();
        let mut sampler = DecodeProgress::new(true);
        let chunks = [
            0,
            32 * 1024,
            64 * 1024 - 1,
            64 * 1024 + 3,
            64 * 1024 + 3,
            100 * 1024,
            300 * 1024,
            400 * 1024,
            512 * 1024 + 7,
        ];
        let reports: Vec<_> = chunks
            .into_iter()
            .filter_map(|frames| sampler.sample(frames, now).map(|kind| (frames, kind)))
            .collect();
        assert_eq!(
            reports,
            [
                (32 * 1024, Dispatch::Timed),
                (64 * 1024 + 3, Dispatch::Milestone),
                (300 * 1024, Dispatch::Milestone),
                (512 * 1024 + 7, Dispatch::Milestone),
            ]
        );
    }

    #[test]
    fn milestone_bypasses_are_bounded_even_for_u64_max() {
        let now = Instant::now();
        let mut sampler = DecodeProgress::new(true);
        for exponent in 0..8 {
            assert_eq!(
                sampler.sample(FIRST_MILESTONE << exponent, now),
                Some(Dispatch::Milestone)
            );
        }
        assert_eq!(sampler.sample(LAST_MILESTONE * 2, now), None);
        assert_eq!(sampler.sample(u64::MAX, now), None);
        let mut giant_chunk = DecodeProgress::new(true);
        assert_eq!(giant_chunk.sample(u64::MAX, now), Some(Dispatch::Milestone));
        assert_eq!(giant_chunk.sample(u64::MAX, now), None);
    }

    #[test]
    fn ordinary_mode_keeps_first_sample_and_time_gate() {
        let now = Instant::now();
        let mut sampler = DecodeProgress::new(false);
        assert_eq!(sampler.sample(0, now), Some(Dispatch::Timed));
        assert_eq!(
            sampler.sample(
                LAST_MILESTONE,
                now + PROGRESS_THROTTLE - Duration::from_millis(1)
            ),
            None
        );
        assert_eq!(
            sampler.sample(LAST_MILESTONE, now + PROGRESS_THROTTLE),
            Some(Dispatch::Timed)
        );
    }

    #[test]
    fn slow_sampling_resumes_after_a_milestone_without_repeating_counts() {
        let now = Instant::now();
        let mut sampler = DecodeProgress::new(true);
        assert_eq!(sampler.sample(5, now), Some(Dispatch::Timed));
        assert_eq!(
            sampler.sample(FIRST_MILESTONE, now + Duration::from_millis(1)),
            Some(Dispatch::Milestone)
        );
        assert_eq!(
            sampler.sample(FIRST_MILESTONE + 1, now + PROGRESS_THROTTLE),
            None
        );
        let next_window = now + PROGRESS_THROTTLE + Duration::from_millis(1);
        assert_eq!(sampler.sample(FIRST_MILESTONE, next_window), None);
        assert_eq!(
            sampler.sample(FIRST_MILESTONE + 2, next_window),
            Some(Dispatch::Timed)
        );
    }

    #[test]
    fn empty_chunks_keep_timed_heartbeats_before_and_after_matching_rows() {
        use Dispatch::{Milestone, Timed};

        let start = Instant::now();
        let mut sampler = DecodeProgress::new(true);
        let throttle = ProgressThrottle::new(None, 1);
        let milestone = FIRST_MILESTONE;
        let chunks = [
            (0, 0, 0, Some(Timed)),
            (49, 0, 0, None),
            (50, 0, 0, Some(Timed)),
            (100, 0, 0, Some(Timed)),
            (101, milestone, milestone, Some(Milestone)),
            (102, milestone, 0, None),
            (150, milestone, 0, None),
            (151, milestone, 0, Some(Timed)),
            (201, milestone, 0, Some(Timed)),
            (202, milestone * 2, milestone, Some(Milestone)),
        ];
        for (ms, frames, rows, expected) in chunks {
            let dispatch = sampler.sample_chunk(frames, rows, start + Duration::from_millis(ms));
            assert_eq!(dispatch, expected, "at {ms} ms");
            let Some(dispatch) = dispatch else { continue };
            let event = Progress {
                phase: 1,
                stage: "decode".to_string(),
                done: 0,
                total: 1,
                file: None,
                frames_done: frames,
                message: String::new(),
            };
            throttle.last_phase.store(1, Ordering::SeqCst);
            *throttle.last_emit.lock().unwrap() = Some(Instant::now() + Duration::from_secs(60));
            assert_eq!(
                throttle.emit_decode_with_dispatch(event.clone(), dispatch),
                dispatch == Milestone
            );
            if dispatch == Timed {
                *throttle.last_emit.lock().unwrap() = Some(Instant::now() - PROGRESS_THROTTLE);
                assert!(throttle.emit_decode_with_dispatch(event, dispatch));
            }
            assert_eq!(throttle.files_done.load(Ordering::SeqCst), 0);
        }
    }

    #[test]
    fn outer_gate_dispatches_milestones_without_completing_the_file() {
        let throttle = ProgressThrottle::new(None, 1);
        let event = |done| Progress {
            phase: 1,
            stage: "decode".to_string(),
            done,
            total: 1,
            file: None,
            frames_done: FIRST_MILESTONE,
            message: String::new(),
        };
        // Hold the timed gate closed without depending on test execution speed.
        throttle.last_phase.store(1, Ordering::SeqCst);
        *throttle.last_emit.lock().unwrap() = Some(Instant::now() + Duration::from_secs(60));
        assert!(!throttle.emit_decode(event(0)));
        assert!(throttle.emit_decode_with_dispatch(event(0), Dispatch::Milestone));
        assert_eq!(throttle.files_done.load(Ordering::SeqCst), 0);
        assert!(throttle.emit_decode(event(1)));
        assert_eq!(throttle.files_done.load(Ordering::SeqCst), 1);
    }
}
