"""Real native preview and export regressions (no BLF/XLSX Python dependencies)."""

import csv
import struct
import xml.etree.ElementTree as ET
from pathlib import Path
from zipfile import ZipFile

import fast_blf_core as core
import pytest


STD = 0x123
EXT = STD | 0x80000000  # Same arbitration number, distinct full frame ID.
WIDE_NUMBER = "Twin_State"
WIDE_TEXT = "Twin_State_enum_text"  # Twin_State_text is a real numeric signal.
STATES = {-1: "Neg", 0: "Zero", 1: "RealOne", 2: "Two"}
SAMPLES = [(0, 0), (0.25, 2), (0.5, 2), (0.75, -1), (1, 3), (1.25, 1)]


def write_blf(path, frames):
    """Vector BLF: uncompressed LOG_CONTAINER with V1 CAN_MESSAGE objects."""
    payload = bytearray()
    for t, channel, frame_id, raw in sorted(frames):
        payload += struct.pack("<4sHHII", b"LOBJ", 32, 1, 48, 1)
        payload += struct.pack("<IHHQ", 2, 0, 0, round(t * 1_000_000_000))
        payload += struct.pack("<HBBI8s", channel, 0, 8, frame_id, bytes([raw & 255, 42, 43]))
    container = struct.pack("<4sHHIIH6xI4x", b"LOBJ", 16, 1, 32 + len(payload), 10, 0, len(payload))
    date = (2026, 1, 4, 1, 0, 0, 0, 0)
    header = struct.pack(
        "<4sI8B2Q2I16H", b"LOGG", 144, 5, 0, 0, 0, 2, 6, 8, 1,
        144 + len(container) + len(payload), 144 + 32 + len(payload), len(frames), 0,
        *date, *date,
    )
    path.write_bytes(header.ljust(144, b"\0") + container + payload)


@pytest.fixture
def recording(tmp_path):
    dbc1, dbc2 = tmp_path / "ch1.dbc", tmp_path / "ch2.dbc"
    state = ' SG_ State : 0|8@1- (0.5,10) [-54|73.5] "V" Vector__XXX\n'
    dbc1.write_text(
        f'VERSION ""\n\nBO_ {STD} Twin: 8 Vector__XXX\n{state}'
        ' SG_ State_text : 8|8@1+ (1,0) [0|255] "" Vector__XXX\n'
        ' SG_ Twin_State_text : 16|8@1+ (1,0) [0|255] "" Vector__XXX\n\n'
        f'BO_ {EXT} Twin: 8 Vector__XXX\n{state}\n'
        f'VAL_ {STD} State 0 "Zero" 1 "RealOne" ;\n'
        f'VAL_ {STD} State -1 "Neg" 2 "Two" ;\n'
        f'VAL_ {EXT} State 0 "ExtendedZero" ;\n',
        encoding="utf-8",
    )
    dbc2.write_text(
        f'VERSION ""\n\nBO_ {STD} Twin: 8 Vector__XXX\n{state}\n'
        f'VAL_ {STD} State 0 "ChannelTwoZero" ;\n',
        encoding="utf-8",
    )
    blf = tmp_path / "states.blf"
    write_blf(blf, [
        *((t, 1, STD, raw) for t, raw in SAMPLES),
        (0.125, 1, EXT, 0), (0.375, 1, EXT, 0),
        (0, 2, STD, 0), (0.125, 2, STD, 0), (1.25, 2, STD, 0),
    ])
    return dict(blf_paths=[str(blf)], dbc_by_channel={1: str(dbc1), 2: str(dbc2)},
                selected={}, time_format="relative_s")


def convert(config, path, **kwargs):
    opts = dict(config, split_by_message=False, resample_hz=None, export_format="csv",
                out_dir=str(path / "out"), temp_dir=str(path / "tmp"))
    opts.update(kwargs)
    res = core.convert(opts, None)
    assert res["ok"] and not res["errors"] and not res["dbc_errors"], res
    return res["tables"]


def csv_rows(table):
    with Path(table["path"]).open(encoding="utf-8-sig", newline="") as f:
        return {float(row["timestamp"]): row for row in csv.DictReader(f)}


def cell(rows, time, number, text, value, label):
    row = rows[time]
    assert (None if row[number] == "" else float(row[number])) == value
    assert row[text] == label


def test_static_preview_includes_only_enum_signal_metadata(recording):
    out = core.series_for_plot(dict(recording, buckets=100))
    assert out["ok"] and not out["errors"] and not out["dbc_errors"], out
    by_label = {s["enum_values"][0]: s for s in out["series"] if s["signal"] == "State"}
    assert set(by_label) == {"Zero", "ExtendedZero", "ChannelTwoZero"}
    standard = by_label["Zero"]
    assert (standard["enum_values"], standard["factor"], standard["offset"], standard["unit"]) == (STATES, 0.5, 10, "V")
    expected = [10 + 0.5 * raw for _, raw in SAMPLES]
    assert standard["min"] == standard["max"] == standard["mean"] == expected
    assert standard["count"] == len(expected)
    assert standard["mean_all"] == pytest.approx(sum(expected) / len(expected))
    plain = [s for s in out["series"] if s["signal"] != "State"]
    assert {s["signal"] for s in plain} == {"State_text", "Twin_State_text"}
    assert all({"enum_values", "factor", "offset"}.isdisjoint(s) for s in plain)


def test_csv_original_cells_and_default_switch(recording, tmp_path):
    wide, = convert(recording, tmp_path / "wide", decode_enum_text=True)
    rows = csv_rows(wide)
    for t, raw in SAMPLES:
        cell(rows, t, WIDE_NUMBER, WIDE_TEXT, 10 + raw * 0.5, STATES.get(raw, ""))
    cell(rows, 0.125, WIDE_NUMBER, WIDE_TEXT, None, "")
    cell(rows, 0.125, "Ch1_Twin_State", "Ch1_Twin_State_text", 10, "ExtendedZero")
    cell(rows, 0.125, "Ch2_Twin_State", "Ch2_Twin_State_text", 10, "ChannelTwoZero")
    assert float(rows[0]["Twin_State_text"]) == 43

    split = convert(recording, tmp_path / "split", split_by_message=True, decode_enum_text=True)
    assert len(split) == 3 and len({t["path"] for t in split}) == 3
    by_early_label = {}
    for table in split:
        data = csv_rows(table)
        first = data[min(data)]
        by_early_label[first.get("State_enum_text", first.get("State_text"))] = data
    assert set(by_early_label) == {"Zero", "ExtendedZero", "ChannelTwoZero"}
    for t, raw in SAMPLES:
        cell(by_early_label["Zero"], t, "State", "State_enum_text", 10 + raw * 0.5, STATES.get(raw, ""))
    assert float(by_early_label["Zero"][0]["State_text"]) == 42

    default, = convert(recording, tmp_path / "default")
    disabled, = convert(recording, tmp_path / "disabled", decode_enum_text=False)
    assert Path(default["path"]).read_bytes() == Path(disabled["path"]).read_bytes()
    numeric = csv_rows(default)
    assert set(numeric[0]) == {"timestamp", "State_text", "Twin_State_text", WIDE_NUMBER,
                               "Ch1_Twin_State", "Ch2_Twin_State"}
    assert {t: {k: row[k] for k in numeric[t]} for t, row in rows.items()} == numeric


@pytest.mark.parametrize("hz", [None, 8.0], ids=["union", "stream-grid"])
def test_wide_csv_linear_and_hold(recording, tmp_path, hz):
    tab, = convert(recording, tmp_path / "linear", resample_hz=hz, fill_policy="linear", decode_enum_text=True)
    rows = csv_rows(tab)
    cell(rows, 0.125, WIDE_NUMBER, WIDE_TEXT, 10.5, "")  # 0 -> 2 invents code 1.
    cell(rows, 0.375, WIDE_NUMBER, WIDE_TEXT, 11, "Two")  # 2 -> 2 is a constant.
    cell(rows, 1.25, WIDE_NUMBER, WIDE_TEXT, 10.5, "RealOne")
    cell(rows, 0, "Ch1_Twin_State", "Ch1_Twin_State_text", 10, "")  # Numeric pre-clamp.
    cell(rows, 0.125, "Ch1_Twin_State", "Ch1_Twin_State_text", 10, "ExtendedZero")

    tab, = convert(recording, tmp_path / "hold", resample_hz=hz, fill_policy="hold",
                   ffill_max_gap_ms=150, decode_enum_text=True)
    rows = csv_rows(tab)
    cell(rows, 0.125, WIDE_NUMBER, WIDE_TEXT, 10, "Zero")
    cell(rows, 0, "Ch1_Twin_State", "Ch1_Twin_State_text", None, "")
    cell(rows, 0.75, "Ch1_Twin_State", "Ch1_Twin_State_text", None, "")


def test_linear_stream_mask_across_row_chunks(recording, tmp_path):
    blf = tmp_path / "cross_chunk.blf"
    write_blf(blf, [(0, 1, STD, 0), (2499.875, 1, STD, 0), (2500.125, 1, STD, 2)])
    tab, = convert(dict(recording, blf_paths=[str(blf)]), tmp_path / "chunks", resample_hz=8.0,
                   fill_policy="linear", decode_enum_text=True)
    rows = csv_rows(tab)
    assert len(rows) == 20_002
    cell(rows, 2499.875, "State", "State_enum_text", 10, "Zero")
    cell(rows, 2500, "State", "State_enum_text", 10.5, "")
    cell(rows, 2500.125, "State", "State_enum_text", 11, "Two")


def xlsx_rows(table):
    """Read actual cell values, including sparse or shared-string cells."""
    with ZipFile(table["path"]) as book:
        workbook = ET.fromstring(book.read("xl/workbook.xml"))
        names = [s.get("name") for s in workbook.findall(".//{*}sheet")]
        index = names.index(table["sheet"]) + 1
        xml = ET.fromstring(book.read(f"xl/worksheets/sheet{index}.xml"))
        shared = []
        if "xl/sharedStrings.xml" in book.namelist():
            strings = ET.fromstring(book.read("xl/sharedStrings.xml"))
            shared = ["".join(s.itertext()) for s in strings]

    def parse_row(row):
        result = {}
        for c in row.findall("{*}c"):
            column = c.attrib["r"].rstrip("0123456789")
            value = c.findtext("{*}v", default="")
            if c.get("t") == "s":
                value = shared[int(value)]
            elif c.get("t") == "inlineStr":
                value = "".join(c.find("{*}is").itertext())
            result[column] = value
        return result

    head, *records = map(parse_row, xml.findall(".//{*}sheetData/{*}row"))
    rows = [{name: row.get(column, "") for column, name in head.items()} for row in records]
    return {float(row["timestamp"]): row for row in rows}


@pytest.mark.parametrize("split,fmt", [(True, "csv"), (True, "xlsx"), (False, "xlsx")])
def test_resampled_split_and_xlsx_cells(recording, tmp_path, split, fmt):
    tables = convert(recording, tmp_path / fmt, split_by_message=split, export_format=fmt,
                     resample_hz=8.0, fill_policy="linear", decode_enum_text=True)
    reader = csv_rows if fmt == "csv" else xlsx_rows
    decoded = [reader(table) for table in tables]
    if split:
        rows, = [rows for rows in decoded if "State_enum_text" in next(iter(rows.values()))]
        number, text = "State", "State_enum_text"
    else:
        rows, = decoded
        number, text = WIDE_NUMBER, WIDE_TEXT
    cell(rows, 0, number, text, 10, "Zero")
    cell(rows, 0.125, number, text, 10.5, "")
    cell(rows, 0.375, number, text, 11, "Two")
    cell(rows, 0.75, number, text, 9.5, "Neg")
    cell(rows, 1.25, number, text, 10.5, "RealOne")
