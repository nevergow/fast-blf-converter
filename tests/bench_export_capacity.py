"""Measure full-channel export and Qt event-loop responsiveness.

Generate the input using tests/make_bench_blf.py (2000 s, compression 0),
then run this script from the project root in the development environment.
CSV rows and Parquet metadata are independently checked after each timed run.
Parquet verification requires pyarrow.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
import platform
import statistics
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import fast_blf_core as core
from PySide6 import __version__ as qt_version
from PySide6.QtCore import QEventLoop, QTimer, Qt
from PySide6.QtWidgets import QApplication

from gui.main_worker import Worker
from plot_perf_memory import rss_peak


def run_export(config):
    """Use the desktop export worker and measure actual 20 ms timer gaps."""
    loop = QEventLoop()
    worker = Worker("convert", config=config)
    reports, errors, gaps = [], [], []
    timer = QTimer()
    timer.setTimerType(Qt.TimerType.PreciseTimer)
    timer.setInterval(20)
    last = started = time.perf_counter()

    def tick():
        nonlocal last
        now = time.perf_counter()
        gaps.append((now - last) * 1000)
        last = now

    timer.timeout.connect(tick)
    worker.finished_ok.connect(reports.append)
    worker.failed.connect(errors.append)
    worker.finished.connect(loop.quit)
    timer.start()
    worker.start()
    loop.exec()
    elapsed = time.perf_counter() - started
    tick()
    timer.stop()
    worker.wait()
    assert not errors and len(reports) == 1, errors
    report = reports[0]
    assert report["ok"] and not report["downgraded"], report
    gaps.sort()
    return report, {
        "wall_seconds": elapsed,
        "timer_tick_count": len(gaps),
        "timer_gap_p95_ms": statistics.quantiles(gaps, n=100, method="inclusive")[94],
        "timer_gap_max_ms": gaps[-1],
        "process_peak_rss_bytes": rss_peak(),
    }


def verify_tables(report, selected, format_name):
    """Check every exported table, using independent file readers."""
    expected = selected["1"]
    assert len(report["tables"]) == len(expected)
    verified_rows = 0
    output_bytes = 0
    seen = set()
    for table in report["tables"]:
        name = table["message"]
        assert table["channel"] == 1 and name in expected and name not in seen
        seen.add(name)
        path = Path(table["path"])
        output_bytes += path.stat().st_size
        if format_name == "csv":
            with path.open(encoding="utf-8", newline="") as stream:
                reader = csv.reader(stream)
                columns = next(reader)
                rows = sum(1 for _ in reader)
        else:
            import pyarrow.parquet as parquet

            exported = parquet.ParquetFile(path)
            rows = exported.metadata.num_rows
            columns = exported.schema_arrow.names
        assert set(columns) == {"timestamp", *expected[name]}, (name, columns)
        assert rows == table["rows"] == 200_000, table
        verified_rows += rows
    assert verified_rows == report["total_rows"] == 4_000_000
    return {"output_rows": verified_rows, "output_bytes": output_bytes,
            "output_tables": len(seen), "signal_values": verified_rows * 8}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--format", choices=["csv", "parquet"], required=True)
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    assert args.repeat > 0
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    app.setQuitOnLastWindowClosed(False)

    blf = ROOT / "fixtures/bench_huge.blf"
    dbc = ROOT / "fixtures/bench.dbc"
    dbc_map = {channel: str(dbc) for channel in (1, 2, 3)}
    selected = {"1": {f"MSG_{message:X}": [f"Sig{i}" for i in range(8)]
                      for message in range(0x100, 0x114)}}
    scan_start = time.perf_counter()
    scan = core.scan([str(blf)], dbc_map)
    scan_seconds = time.perf_counter() - scan_start
    frames = sum(message["frame_count"] for channel in scan["channels"].values()
                 for message in channel["messages"])
    assert frames == 4_082_000 and blf.stat().st_size == 196_120_016
    samples = []
    for _ in range(args.repeat):
        with tempfile.TemporaryDirectory(prefix="fblf-export-bench-") as tmp:
            config = {
                "blf_paths": [str(blf)], "dbc_by_channel": dbc_map,
                "selected": selected, "split_by_message": True, "resample_hz": None,
                "export_format": args.format, "time_format": "relative_s",
                "out_dir": tmp, "temp_dir": str(Path(tmp) / ".tmp"),
                "memory_budget_mb": 1536, "ffill": False,
            }
            report, sample = run_export(config)
            sample.update(verify_tables(report, selected, args.format))
            samples.append(sample)
            print(json.dumps(sample), flush=True)
    with blf.open("rb") as stream:
        checksum = hashlib.file_digest(stream, "sha256").hexdigest()
    result = {
        "environment": {"platform": platform.platform(), "logical_cpus": os.cpu_count(),
                        "python": platform.python_version(), "pyside": qt_version,
                        "core_version": core.version(), "qt_platform": app.platformName()},
        "fixture": {"bytes": blf.stat().st_size, "frames": frames, "sha256": checksum,
                    "selected_channel": 1, "selected_signals": 160, "selected_frames": 4_000_000},
        "scan_seconds": scan_seconds,
        "format": args.format,
        "split_by_message": True,
        "resampling": False,
        "timer_interval_ms": 20,
        "memory_budget_mib": 1536,
        "samples": samples,
        "median_wall_seconds": statistics.median(sample["wall_seconds"] for sample in samples),
        "worst_timer_gap_ms": max(sample["timer_gap_max_ms"] for sample in samples),
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    main()
