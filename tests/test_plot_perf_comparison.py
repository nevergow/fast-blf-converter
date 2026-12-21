"""Verify the persisted phase-2 comparison against the measured JSON inputs."""
import copy
import json
from pathlib import Path

import pytest

from compare_plot_perf import compare


def test_phase_comparison_matches_measured_artifacts():
    directory = Path(__file__).resolve().parents[1] / "docs/performance"
    baseline = json.loads((directory / "baseline.json").read_text())
    final = json.loads((directory / "final.json").read_text())
    saved = json.loads((directory / "comparison.json").read_text())
    assert compare(baseline, final) == saved

    different_fixture = copy.deepcopy(final)
    different_fixture["fixture_sha256"]["blf"] = "different"
    with pytest.raises(AssertionError, match="fixture_sha256"):
        compare(baseline, different_fixture)

    different_view = copy.deepcopy(final)
    different_view["window"]["device_pixel_ratio"] += 1
    with pytest.raises(AssertionError, match="window"):
        compare(baseline, different_view)
