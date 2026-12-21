"""Smoke-test the benchmark through the real GUI and native session."""
import json
from pathlib import Path
import subprocess
import sys

from make_plot_perf_fixture import generate


def test_benchmark_records_real_queries_paints_and_spikes(tmp_path):
    fixture = tmp_path / "fixture"
    generate(fixture, ticks=64)
    output = tmp_path / "result.json"
    benchmark = Path(__file__).with_name("bench_plot_perf.py")
    subprocess.run([sys.executable, str(benchmark), "--fixture-dir", str(fixture),
                    "--output", str(output), "--repeat", "2", "--smoke", "--stability-cycles", "1"],
                   check=True, capture_output=True, text=True, timeout=120)
    result = json.loads(output.read_text())
    assert (result["frame_count"], result["signal_count"]) == (384, 24)
    assert len(result["golden_spikes"]) == 24
    assert result["window"]["mode"] == "lanes"
    assert result["environment"]["qt_platform"] == "offscreen"
    assert result["rss_peak_bytes"] > 0
    stability = result["stability"]
    assert stability["cache_invariants"] == "passed" and stability["golden_spikes_after_repeats"] == 24
    assert len(stability["samples"]) == 3 and stability["warmup"]["rss_current_bytes"] > 0
    assert stability["after_clear_session"]["pyramid_bytes"] == 0
    assert stability["after_clear_session"]["waveform_caches"] == 0
    for name in ("zoom", "pan", "hover", "cursor_a", "cursor_b"):
        operation = result["operations"][name]
        assert operation["samples"] == 2 and operation["paint_count"] >= 2
        assert operation["qt_paint_including_path_build"]["p95_ms"] > 0
        assert operation["qt_paint_per_interaction"]["count"] == 2
        assert operation["event_dispatch"]["count"] == 2
        assert all(q["array_encoding"] == "f64-native" and q["buckets"] <= q["width"]
                   for q in operation["queries"])
        if name in ("zoom", "pan"):
            assert operation["view_calls"] >= 2
            assert operation["rust_query"]["p50_ms"] > 0
            assert operation["pyo3_transfer"]["p50_ms"] > 0
        elif operation["view_calls"] == 0:
            assert operation["rust_query"] is None and operation["pyo3_transfer"] is None
