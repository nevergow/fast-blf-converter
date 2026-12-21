"""Repeat equal interaction batches and verify bounded caches and teardown."""
from __future__ import annotations

import gc
import tracemalloc

from plot_perf_memory import current_rss, rss_peak


def stability_probe(app, workspace, canvas, session, probe, cycle, verify, *, cycles: int, rounds: int = 3):
    """Measure outside latency samples, including live Python heap and process RSS.

    Warm one complete interaction cycle first. Check equal cache ownership over
    repeated batches, then clear the preview through its regular lifecycle API.
    The RSS observations are reported separately from the primary benchmark peak.
    """
    def sample() -> dict:
        # Probe histories are intentional measurement allocations. Drop them
        # before sampling the application's live memory.
        probe.queries.clear()
        probe.frames.clear()
        probe.paths.clear()
        app.processEvents()
        gc.collect()
        info = session.info()
        pixmap = canvas._backing_pixmap
        return {
            "rss_current_bytes": current_rss(), "rss_peak_bytes": rss_peak(),
            "python_live_bytes": tracemalloc.get_traced_memory()[0],
            "pyramid_bytes": info["pyramid_bytes"], "pyramid_budget_bytes": info["pyramid_budget_bytes"],
            "active_keys": len(canvas.active_keys()), "waveform_caches": len(canvas._cache),
            "tab_caches": len(canvas._tab_cache_store), "geometry_entries": len(canvas._geometry),
            "backing_bytes": pixmap.width() * pixmap.height() * pixmap.depth() // 8 if pixmap else 0,
        }

    tracemalloc.start()
    try:
        cycle()
        warm = sample()
        assert 0 < warm["pyramid_bytes"] <= warm["pyramid_budget_bytes"]
        assert warm["waveform_caches"] < warm["active_keys"]
        samples = []
        refiner_before = canvas.refinement_counts()
        for _ in range(rounds):
            for _ in range(cycles):
                cycle()
            row = sample()
            for key in ("pyramid_bytes", "active_keys", "waveform_caches", "tab_caches",
                        "geometry_entries", "backing_bytes"):
                assert row[key] == warm[key], f"cache ownership changed: {key} {warm[key]} → {row[key]}"
            assert not canvas.refinement_pending()
            samples.append(row)
        refiner_after = canvas.refinement_counts()
        assert refiner_after["failed"] == refiner_before["failed"]
        checked = verify()
        assert len(checked) == 24

        workspace.clear_session()
        app.processEvents()
        gc.collect()
        closed = sample()
        for key in ("pyramid_bytes", "active_keys", "waveform_caches", "tab_caches",
                    "geometry_entries", "backing_bytes"):
            assert closed[key] == 0, f"preview close retained {key}={closed[key]}"
        assert canvas.session is None and not canvas.refinement_pending()
        return {"rounds": rounds, "cycles_per_round": cycles, "warmup": warm, "samples": samples,
                "after_clear_session": closed, "cache_invariants": "passed",
                "golden_spikes_after_repeats": len(checked),
                "refinement_counts": {k: refiner_after[k] - refiner_before[k] for k in refiner_after},
                "rss_growth_after_warmup_bytes": samples[-1]["rss_current_bytes"] - warm["rss_current_bytes"],
                "python_live_growth_after_warmup_bytes": samples[-1]["python_live_bytes"] - warm["python_live_bytes"]}
    finally:
        tracemalloc.stop()
