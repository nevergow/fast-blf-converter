#!/usr/bin/env python3
"""Compare the fixed GUI benchmark baseline with final phase-2 acceptance."""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path


OPERATIONS = ("zoom", "pan", "hover", "cursor_a", "cursor_b")
TIMINGS = ("rust_query", "pyo3_transfer", "qt_paint_including_path_build",
           "rust_query_per_interaction", "pyo3_transfer_per_interaction", "qt_paint_per_interaction",
           "event_dispatch", "first_paint_latency", "settled_latency")
STATISTICS = ("mean_ms", "p50_ms", "p95_ms", "p99_ms")


def change(old, new):
    return {"baseline": old, "final": new,
            "reduction_pct": (old - new) / old * 100 if old is not None and new is not None and old > 0 else None}


def _high_ranges(operation):
    width = max(q["width"] for q in operation["queries"])
    return [q["range"] for q in operation["queries"] if q["width"] == width]


def compare(baseline: dict, final: dict) -> dict:
    for key in ("schema_version", "fixture_sha256", "frame_count", "signal_count", "repeat", "window", "environment", "golden_spikes"):
        assert baseline[key] == final[key], f"benchmark mismatch: {key}"
    assert (final["frame_count"], final["signal_count"]) == (2_400_000, 24)
    assert len(final["golden_spikes"]) == 24
    operations = {}
    for name in OPERATIONS:
        old, new = baseline["operations"][name], final["operations"][name]
        assert old["samples"] == new["samples"] == final["repeat"]
        assert all(not q["truncated"] and q.get("array_encoding") == "f64-native"
                   for q in new["queries"])
        if name in ("zoom", "pan"):
            before, after = _high_ranges(old), _high_ranges(new)
            assert len(before) == len(after) == final["repeat"]
            assert all(math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-6)
                       for old_range, new_range in zip(before, after, strict=True)
                       for a, b in zip(old_range, new_range, strict=True)), f"time ranges changed: {name}"
            for metric in ("rust_query_per_interaction", "pyo3_transfer_per_interaction"):
                assert new[metric]["p50_ms"] < old[metric]["p50_ms"], f"{name}: {metric}"
        else:
            assert new["backing_hits"] == new["paint_count"] and new["backing_builds"] == 0
        # The phase acceptance compares each operation to its measured original
        # latency, including the final settled frame, not a synthetic FPS target.
        for percentile in ("p50_ms", "p95_ms", "p99_ms"):
            assert new["settled_latency"][percentile] < old["settled_latency"][percentile], name
        operations[name] = {
            metric: {stat: change((old[metric] or {}).get(stat), (new[metric] or {}).get(stat))
                     for stat in STATISTICS}
            for metric in TIMINGS
        }
        operations[name]["paint_count"] = change(old["paint_count"], new["paint_count"])
        operations[name]["fps_estimate_from_mean_paint"] = {
            "baseline": old["fps_estimate_from_mean_paint"], "final": new["fps_estimate_from_mean_paint"]}

    async_info = final["async_refinement"]
    counts = async_info["measured_counts"]
    assert counts["started"] == counts["applied"] == final["repeat"] * 2
    assert counts["failed"] == counts["discarded"] == 0
    assert async_info["stale_request_test"]["result"] == "passed"
    assert async_info["stale_request_test"]["discarded"] >= 1
    stability = final["stability"]
    assert stability["cache_invariants"] == "passed" and stability["golden_spikes_after_repeats"] == 24
    assert stability["rounds"] == len(stability["samples"]) >= 3 and stability["cycles_per_round"] >= 1
    assert stability["refinement_counts"]["failed"] == 0
    assert all(stability["after_clear_session"][k] == 0 for k in (
        "pyramid_bytes", "active_keys", "waveform_caches", "tab_caches", "geometry_entries", "backing_bytes"))
    return {"schema_version": 1, "fixture_sha256": final["fixture_sha256"],
            "frame_count": final["frame_count"], "signal_count": final["signal_count"],
            "repeat": final["repeat"], "window": final["window"], "environment": final["environment"],
            "operations": operations, "rss_peak_bytes": change(baseline["rss_peak_bytes"], final["rss_peak_bytes"]),
            "golden_spikes": len(final["golden_spikes"]), "async_refinement": async_info,
            "stability": stability, "comparison_checks": "passed"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("final", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = compare(json.loads(args.baseline.read_text()), json.loads(args.final.read_text()))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({"output": str(args.output), "checks": result["comparison_checks"],
                      "golden_spikes": result["golden_spikes"]}))


if __name__ == "__main__":
    main()
