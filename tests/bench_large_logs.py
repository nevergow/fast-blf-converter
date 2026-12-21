"""Exercise scan, waveform preview, and selected export for over 14 GiB of BLFs.

Uses the 2000-second uncompressed bench_huge.blf fixture. The input files
repeat its payload but have consecutive wall-clock start times, simulating
rolling recordings. On APFS, copy-on-write clones avoid duplicating storage.
File generation and Parquet verification are excluded from operation timings.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import time

import fast_blf_core as core
from can.io.blf import FILE_HEADER_STRUCT, timestamp_to_systemtime
import pyarrow.parquet as parquet

from plot_perf_memory import rss_peak

ROOT = Path(__file__).resolve().parent.parent
SIGNAL_KEY = "ch1/MSG_100/Sig0"
FRAMES_PER_FILE = 4_082_000
SIGNAL_SAMPLES_PER_FILE = 200_000
SECONDS_PER_FILE = 2000


def create_slices(source, directory, count):
    paths = []
    for index in range(count):
        target = directory / f"slice_{index:03}.blf"
        if sys.platform == "darwin":
            # APFS clones have independent headers but initially share data blocks.
            subprocess.run(["cp", "-c", str(source), str(target)], check=True)
        else:
            shutil.copyfile(source, target)
        start = 1_704_067_200 + index * SECONDS_PER_FILE
        with target.open("r+b") as stream:
            header = list(FILE_HEADER_STRUCT.unpack(stream.read(FILE_HEADER_STRUCT.size)))
            header[14:22] = timestamp_to_systemtime(start)
            header[22:30] = timestamp_to_systemtime(start + SECONDS_PER_FILE - 0.01)
            stream.seek(0)
            stream.write(FILE_HEADER_STRUCT.pack(*header))
        paths.append(str(target))
    return paths


def benchmark(directory, count):
    source = ROOT / "fixtures/bench_huge.blf"
    assert source.stat().st_size == 196_120_016
    dbc = str(ROOT / "fixtures/bench.dbc")
    paths = create_slices(source, directory, count)
    input_bytes = sum(Path(path).stat().st_size for path in paths)
    expected_frames = count * FRAMES_PER_FILE
    expected_samples = count * SIGNAL_SAMPLES_PER_FILE
    dbc_map = {channel: dbc for channel in (1, 2, 3)}
    selected = {"1": {"MSG_100": ["Sig0"]}}
    config = {
        "blf_paths": paths, "dbc_by_channel": dbc_map, "selected": selected,
        "time_format": "relative_s", "cache_dir": str(directory / "cache"),
        "cache_budget_mb": 1024, "preview_keys": [SIGNAL_KEY],
    }
    print(f"Prepared {count} BLFs, {input_bytes / 2**30:.2f} GiB", flush=True)
    started = time.perf_counter()
    scan = core.scan(paths, dbc_map)
    scan_seconds = time.perf_counter() - started
    frames = sum(message["frame_count"] for channel in scan["channels"].values()
                 for message in channel["messages"])
    assert frames == expected_frames
    assert len(scan["files"]) == count and all(file["ok"] for file in scan["files"])
    print(f"Scanned {frames:,} frames in {scan_seconds:.2f}s", flush=True)

    first_preview = []

    def progress(event):
        if event.get("stage") == "preview_chunk" and not first_preview:
            assert event["partial_preview"]["series"], event
            first_preview.append(time.perf_counter() - started)

    started = time.perf_counter()
    session = core.open_plot_session(config, progress)
    cache_seconds = time.perf_counter() - started
    try:
        info = session.info()
        assert first_preview and not info["cache_hit"]
        started = time.perf_counter()
        result = session.add_signals([SIGNAL_KEY])
        activation_seconds = time.perf_counter() - started
        assert result["pending"] == 0
        stats = session.stats([SIGNAL_KEY])[0]
        assert stats["count"] == expected_samples and not stats["pending"], stats
        assert stats["vmin"] == 0.0 and stats["vmax"] == 127.5, stats
        start, end = info["t_min"], info["t_max"]
        assert abs((end - start) - (count * SECONDS_PER_FILE - 0.01)) < 0.002
        started = time.perf_counter()
        view = session.view_keys(start, end, 1000, [SIGNAL_KEY])
        view_ms = (time.perf_counter() - started) * 1000
        series = view["series"][0]
        assert not view["truncated"] and min(series["min"]) == 0.0
        assert max(series["max"]) == 127.5
        print(f"Built preview cache in {cache_seconds:.2f}s, "
              f"verified {stats['count']:,} samples", flush=True)
    finally:
        session.close()

    export_config = {
        "blf_paths": paths, "dbc_by_channel": dbc_map, "selected": selected,
        "split_by_message": True, "resample_hz": None, "export_format": "parquet",
        "time_format": "relative_s", "memory_budget_mb": 1536, "ffill": False,
        "out_dir": str(directory / "export"), "temp_dir": str(directory / "temp"),
    }
    started = time.perf_counter()
    exported = core.convert(export_config)
    export_seconds = time.perf_counter() - started
    assert exported["ok"] and not exported["downgraded"], exported
    assert exported["total_rows"] == expected_samples and len(exported["tables"]) == 1
    output = Path(exported["tables"][0]["path"])
    checked = parquet.ParquetFile(output)
    assert checked.metadata.num_rows == expected_samples
    assert set(checked.schema_arrow.names) == {"timestamp", "Sig0"}
    print(f"Exported and verified {expected_samples:,} rows in {export_seconds:.2f}s", flush=True)

    return {
        "environment": {"platform": platform.platform(), "logical_cpus": os.cpu_count(),
                        "python": platform.python_version(), "core_version": core.version()},
        "input": {"files": count, "bytes": input_bytes, "frames": frames,
                  "duration_s": count * SECONDS_PER_FILE, "fixture": "bench_huge.blf",
                  "generation": "repeated payload with consecutive wall-clock headers"},
        "scan_seconds": scan_seconds,
        "preview": {"selected_signal": SIGNAL_KEY, "selected_samples": stats["count"],
                    "cache_budget_mib": config["cache_budget_mb"],
                    "cache_bytes": info["cache_bytes"], "cache_seconds": cache_seconds,
                    "first_preview_seconds": first_preview[0],
                    "activation_seconds": activation_seconds, "overview_query_ms": view_ms,
                    "overview_min": min(series["min"]), "overview_max": max(series["max"])},
        "export": {"format": "parquet", "selected_signal": SIGNAL_KEY,
                   "verified_rows": expected_samples, "wall_seconds": export_seconds,
                   "output_bytes": output.stat().st_size},
        "process_peak_rss_bytes": rss_peak(),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--files", type=int, default=77)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    assert args.files > 0
    with tempfile.TemporaryDirectory(prefix="fblf-large-bench-") as tmp:
        results = benchmark(Path(tmp), args.files)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(results, indent=2) + "\n")
    print(json.dumps(results), flush=True)


if __name__ == "__main__":
    main()
