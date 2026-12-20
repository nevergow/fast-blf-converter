"""Real native exports: invalid scaling, window CSV state text and HTML state table."""

import atexit
import csv
import math
import os
import tempfile
from pathlib import Path

import pytest

# Isolate every user-facing config/log/cache location before importing GUI code.
_ISOLATED_ENV_KEYS = (
    ("HOME", "home"),
    ("TMPDIR", "tmp"),
    ("FBLF_CONFIG_DIR", "config"),
    ("FAST_BLF_LOG_DIR", "logs"),
    ("XDG_CONFIG_HOME", "xdg"),
)
_ISOLATION_ROOT_DIR = tempfile.TemporaryDirectory(prefix="fast-blf-enum-exports-")
atexit.register(_ISOLATION_ROOT_DIR.cleanup)
_ISOLATION_ROOT = Path(_ISOLATION_ROOT_DIR.name)
_SAVED_ENV = {name: os.environ.get(name) for name, _ in _ISOLATED_ENV_KEYS}
for _env_name, _sub in _ISOLATED_ENV_KEYS:
    _env_dir = _ISOLATION_ROOT / _sub
    _env_dir.mkdir(parents=True, exist_ok=True)
    os.environ[_env_name] = str(_env_dir)
os.environ["QT_QPA_PLATFORM"] = "offscreen"

try:
    import fast_blf_core as core  # noqa: E402
    from PySide6.QtWidgets import QApplication  # noqa: E402

    from gui import plot_format, plot_view, report_html  # noqa: E402
    from test_dbc_enum_native import recording  # noqa: E402
finally:
    for _env_name, _original in _SAVED_ENV.items():
        if _original is None:
            os.environ.pop(_env_name, None)
        else:
            os.environ[_env_name] = _original


@pytest.fixture(autouse=True)
def _isolate_user_config(tmp_path, monkeypatch):
    for env_name, sub in (
        ("HOME", "home"),
        ("TMPDIR", "tmp"),
        ("FBLF_CONFIG_DIR", "config"),
        ("FAST_BLF_LOG_DIR", "logs"),
        ("XDG_CONFIG_HOME", "xdg"),
    ):
        target = tmp_path / sub
        target.mkdir(parents=True, exist_ok=True)
        monkeypatch.setenv(env_name, str(target))
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    yield


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _strip_val_blocks(text: str) -> str:
    return "".join(
        line for line in text.splitlines(keepends=True)
        if not line.lstrip().startswith("VAL_")
    )


def _export_static(app, data, target: Path, time_format: str = "relative_s") -> list[list[str]]:
    ws = plot_view.PreviewWorkspace()
    try:
        ws.resize(1200, 700)
        ws.set_static_data(data, time_format=time_format, settings={"mode": "lanes"})
        ws.show()
        app.processEvents()
        ws.canvas.reset_view()
        app.processEvents()
        ws.export_window_csv(str(target))
    finally:
        ws.shutdown()
        ws.close()
        app.processEvents()
    assert target.exists()
    return list(csv.reader(target.open(encoding="utf-8-sig", newline="")))


def _export_session(app, cfg: dict, target: Path, view: tuple[float, float]) -> list[list[str]]:
    session = core.open_plot_session(cfg)
    info = session.info()
    keys = [row["key"] for row in info["signals"] if row["signal"] == "State"]
    assert keys and session.add_signals(keys)["pending"] == 0
    info = session.info()
    ws = plot_view.PreviewWorkspace()
    try:
        ws.resize(1200, 700)
        ws.set_session(
            session, info, config=cfg, initial_keys=keys, active_tab_keys=keys,
            time_format=cfg["time_format"], settings={"mode": "lanes", "visible": keys},
        )
        ws.show()
        app.processEvents()
        ws.canvas.set_view_window(view[0], view[1], coarse=False)
        app.processEvents()
        # One-pixel native view: real mixed buckets when samples disagree, otherwise a stable bucket.
        ws.canvas._request_view(1, force=True)
        app.processEvents()
        ws.export_window_csv(str(target))
    finally:
        ws.shutdown()
        ws.close()
        app.processEvents()
    assert target.exists()
    return list(csv.reader(target.open(encoding="utf-8-sig", newline="")))


def _as_rows(rows: list[list[str]]) -> tuple[list[str], list[dict[str, str]]]:
    header, body = rows[0], rows[1:]
    return header, [dict(zip(header, row)) for row in body]


def test_python_enum_lookup_keeps_valid_scaling_and_rejects_invalid_factor():
    lookup = plot_format._lookup_enum_label
    meta = {"enum_values": {-1: "Neg", 0: "Zero", 2: "Two"}, "factor": 0.5, "offset": 10.0}
    assert lookup(10.0, meta) == "Zero"
    assert lookup(11.0, meta) == "Two"
    assert lookup(9.5, meta) == "Neg"
    assert lookup(10.0004, meta) == "Zero"  # within 1e-3 raw-code tolerance
    assert lookup(10.002, meta) is None
    assert lookup(10.5, meta) is None
    assert lookup(10.0, {**meta, "factor": 1.0, "offset": 0.0}) is None  # code 10 is unknown
    assert lookup(4.0, {"enum_values": {2: "Two"}, "factor": 2.0, "offset": 0.0}) == "Two"
    assert lookup(1.0, {"enum_values": {0: "Zero"}, "factor": -1.0, "offset": 1.0}) == "Zero"

    for bad_factor in (0.0, -0.0, math.nan, math.inf, -math.inf):
        bad = {"enum_values": {0: "Zero", 1: "One"}, "factor": bad_factor, "offset": 0.0}
        assert lookup(0.0, bad) is None, bad_factor
        assert lookup(1.0, bad) is None, bad_factor
        scaled = {"enum_values": {0: "Zero"}, "factor": bad_factor, "offset": 10.0}
        assert lookup(10.0, scaled) is None, bad_factor


def test_static_enum_window_csv_adds_text_without_changing_numeric_columns(app, recording, tmp_path):
    static = core.series_for_plot(dict(recording, buckets=100))
    assert static["ok"] and not static["errors"] and not static["dbc_errors"], static
    enum_rows = _export_static(app, static, tmp_path / "static_enum.csv")
    header, rows = _as_rows(enum_rows)
    by_time = {float(row["timestamp_s"]): row for row in rows}

    expected_header = [
        "timestamp_s",
        "ch1/Twin/State_min", "ch1/Twin/State_max", "ch1/Twin/State_mean", "ch1/Twin/State_text",
        "ch1/Twin/State_text_min", "ch1/Twin/State_text_max", "ch1/Twin/State_text_mean",
        "ch1/Twin/Twin_State_text_min", "ch1/Twin/Twin_State_text_max", "ch1/Twin/Twin_State_text_mean",
        "ch1/Twin@80000123/State_min", "ch1/Twin@80000123/State_max", "ch1/Twin@80000123/State_mean",
        "ch1/Twin@80000123/State_text",
        "ch2/Twin/State_min", "ch2/Twin/State_max", "ch2/Twin/State_mean", "ch2/Twin/State_text",
    ]
    assert header == expected_header
    zero = by_time[0.00625]
    assert (zero["ch1/Twin/State_min"], zero["ch1/Twin/State_max"], zero["ch1/Twin/State_mean"]) == (
        "10.0", "10.0", "10.0")
    assert zero["ch1/Twin/State_text"] == "Zero"
    two = by_time[0.25625000000000003]
    assert float(two["ch1/Twin/State_min"]) == 11.0
    assert two["ch1/Twin/State_text"] == "Two"
    # Raw code 3 has no VAL_ definition: keep the numeric values, empty text.
    unknown = by_time[1.00625]
    assert float(unknown["ch1/Twin/State_min"]) == 11.5
    assert unknown["ch1/Twin/State_text"] == ""
    def at(time_ms):
        return by_time[min(by_time, key=lambda t: abs(t - time_ms))]

    assert at(0.13125)["ch1/Twin@80000123/State_text"] == "ExtendedZero"
    assert by_time[0.00625]["ch2/Twin/State_text"] == "ChannelTwoZero"
    assert by_time[0.00625]["ch1/Twin/State_text_min"].startswith("42")  # plain numeric signal untouched

    plain_static = {
        **static,
        "series": [
            {k: v for k, v in item.items() if k not in ("enum_values", "factor", "offset")}
            for item in static["series"]
        ],
    }
    plain_rows = _export_static(app, plain_static, tmp_path / "static_plain.csv")
    plain_header, plain_body = _as_rows(plain_rows)
    assert plain_header == [name for name in header if not name.endswith("_text")]
    assert len(plain_body) == len(rows)
    for enum_row, plain_row in zip(rows, plain_body):
        assert enum_row["timestamp_s"] == plain_row["timestamp_s"]
        for column in plain_header[1:]:
            assert enum_row[column] == plain_row[column]


def test_session_enum_window_csv_mixed_bucket_is_empty_and_stable_state_is_exact(
        app, recording, tmp_path):
    cfg = dict(recording, cache_dir=str(tmp_path / "cache"))
    mixed_rows = _export_session(app, cfg, tmp_path / "session_mixed.csv", (0.0, 0.3))
    header, mixed = _as_rows(mixed_rows)
    assert header == [
        "timestamp_s",
        "ch1/Twin/State_min", "ch1/Twin/State_max", "ch1/Twin/State_mean", "ch1/Twin/State_text",
        "ch1/Twin@80000123/State_min", "ch1/Twin@80000123/State_max",
        "ch1/Twin@80000123/State_mean", "ch1/Twin@80000123/State_text",
        "ch2/Twin/State_min", "ch2/Twin/State_max", "ch2/Twin/State_mean", "ch2/Twin/State_text",
    ]
    assert len(mixed) == 1
    row = mixed[0]
    assert (float(row["ch1/Twin/State_min"]), float(row["ch1/Twin/State_max"])) == (10.0, 11.0)
    assert float(row["ch1/Twin/State_mean"]) == 10.5
    assert row["ch1/Twin/State_text"] == ""  # 0 and 2 mixed; mean 10.5 is not a state
    assert row["ch1/Twin@80000123/State_text"] == "ExtendedZero"
    assert row["ch2/Twin/State_text"] == "ChannelTwoZero"

    stable_rows = _export_session(app, cfg, tmp_path / "session_stable.csv", (0.2, 0.45))
    _stable_header, stable = _as_rows(stable_rows)
    assert len(stable) == 1
    stable_row = stable[0]
    assert (float(stable_row["ch1/Twin/State_min"]), float(stable_row["ch1/Twin/State_max"])) == (
        11.0, 11.0)
    assert stable_row["ch1/Twin/State_text"] == "Two"
    assert stable_row["ch1/Twin@80000123/State_text"] == "ExtendedZero"
    assert stable_row["ch2/Twin/State_text"] == ""

    dbc_plain = {channel: tmp_path / f"plain_ch{channel}.dbc"
                 for channel in recording["dbc_by_channel"]}
    for channel, dst in dbc_plain.items():
        src = Path(recording["dbc_by_channel"][channel])
        dst.write_text(_strip_val_blocks(src.read_text(encoding="utf-8")), encoding="utf-8")
    plain_cfg = dict(recording, dbc_by_channel={k: str(v) for k, v in dbc_plain.items()},
                     cache_dir=str(tmp_path / "plain_cache"))
    plain_rows = _export_session(app, plain_cfg, tmp_path / "session_plain.csv", (0.2, 0.45))
    plain_header, plain_body = _as_rows(plain_rows)
    assert plain_header == [name for name in header if not name.endswith("_text")]
    assert len(plain_body) == len(stable)
    for column in plain_header:
        assert stable_row[column] == plain_body[0][column]


def test_report_states_definition_is_escaped_and_absent_without_enum(app, recording, tmp_path):
    dbc1 = tmp_path / "danger.dbc"
    dbc1.write_text(
        Path(recording["dbc_by_channel"][1]).read_text(encoding="utf-8").replace(
            '"Two"', '"Type <A&B>"'),
        encoding="utf-8",
    )
    cfg = dict(recording, dbc_by_channel={**recording["dbc_by_channel"], 1: str(dbc1)})
    static = core.series_for_plot(dict(cfg, buckets=100))
    assert static["ok"]
    report_path = tmp_path / "danger.html"
    result = report_html.generate_report(
        static, {"title": "Enum", "version": "test", "time_format": "relative_s"}, report_path)
    assert result["ok"], result
    html = report_path.read_text(encoding="utf-8")
    assert "状态定义" in html
    assert "-1=Neg, 0=Zero, 1=RealOne, 2=Type &lt;A&amp;B&gt;" in html
    assert "2=Type <A&B>" not in html
    assert "<A&B>" not in html
    assert "0=ExtendedZero" in html and "0=ChannelTwoZero" in html

    plain_dbc = {channel: tmp_path / f"report_plain_ch{channel}.dbc"
                 for channel in recording["dbc_by_channel"]}
    for channel, dst in plain_dbc.items():
        src = Path(recording["dbc_by_channel"][channel])
        dst.write_text(_strip_val_blocks(src.read_text(encoding="utf-8")), encoding="utf-8")
    plain_static = core.series_for_plot(dict(
        recording, dbc_by_channel={k: str(v) for k, v in plain_dbc.items()}, buckets=100))
    assert plain_static["ok"]
    plain_path = tmp_path / "plain.html"
    plain_result = report_html.generate_report(
        plain_static, {"title": "Plain", "version": "test", "time_format": "relative_s"}, plain_path)
    assert plain_result["ok"], plain_result
    plain_html = plain_path.read_text(encoding="utf-8")
    assert "状态定义" not in plain_html
    assert "<th data-col='3'>单位</th><th class='num' data-col='4' data-num='1'>原始点数</th>" in plain_html
    assert "data-col='10'" in plain_html
