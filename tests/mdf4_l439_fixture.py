"""Synthetic "L439-like" ASAM MDF 4.10 fixture builder (test helper only).

This is *not* a copy of any customer log.  It mirrors the structural shape that
the second real-world MDF 4.10 report (``L439``) showed, so regressions in the
handling of that shape are caught by normal ``pytest`` runs:

* file suffix ``.mdf`` but an IDBLOCK that says MDF 4.10;
* HD ``flags = 0`` with a valid ``start_time_ns`` (2026-11-24 16:24:44.906);
* 121 DG blocks, each with exactly one CG (1:1), and the DG data link points
  *directly* at a ``##DZ`` block (no ``##HL`` / ``##DL`` wrapper);
* every DZ is plain deflate (``dz_zip_type = 0``, no transpose);
* 1,231 ``##CN`` blocks = 121 time masters + 1,110 fixed-length channels;
* 738 channels have bit counts that are not multiples of 8
  (1 / 2 / 3 / 12 / 13 / 14 / 15 bit), all starting at byte boundaries
  (``cn_bit_offset = 0``);
* 281 channels carry a ``cc_type = 7`` text-table conversion;
* 167 cross-CG duplicate signal names and 105 names with spaces / ``::`` / dots.
"""
from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

N_GROUPS = 121
N_FIXED = 1110
N_CN = N_FIXED + N_GROUPS
N_RECORDS = 20
NON_BYTE_BITS = (1, 2, 3, 12, 13, 14, 15)
BYTE_BITS = (8, 16, 32, 64)
NON_BYTE_SIGNALS = 738
N_TABX = 281
N_DUPLICATE_NAMES = 167
N_SPECIAL_NAMES = 105
N_UNIQUE_NAMES = N_FIXED - N_DUPLICATE_NAMES

START_NS = (
    int(datetime(2026, 11, 24, 16, 24, 44, tzinfo=timezone.utc).timestamp())
    * 1_000_000_000
    + 906_000_000
)
TABX_TEXTS = {0: "Off", 1: "On", 2: "Standby"}
TABX_DEFAULT = "Unknown"


@dataclass
class L439Signal:
    name: str
    bit_count: int
    byte_offset: int
    byte_len: int
    signed: bool
    data_type: int
    enum_values: Optional[dict[int, str]]
    raw: list[int]

    @property
    def expected(self) -> list:
        """Physically decoded values (enum conversions stay numeric keys)."""
        if self.enum_values is not None or not self.signed:
            return list(self.raw)
        sign = 1 << (self.bit_count - 1)
        mask = (1 << self.bit_count) - 1
        out = []
        for value in self.raw:
            v = value & mask
            out.append(v - (1 << self.bit_count) if v & sign else v)
        return out


@dataclass
class L439Group:
    acq_name: str
    message_name: str
    signals: list[L439Signal]
    record_size: int
    time_s: list[float]


@dataclass
class L439Fixture:
    path: Path
    groups: list[L439Group]
    special_names: list[str]
    tabx_names: set[str]
    duplicate_names: dict[str, list[str]]  # signal name -> message names carrying it

    def signal(self, name: str) -> L439Signal:
        for g in self.groups:
            for s in g.signals:
                if s.name == name:
                    return s
        raise KeyError(name)


def _build_name_layout() -> list[list[str]]:
    """Return the (per-group) ordered signal names, guaranteed unique per group."""
    specials: list[str] = []
    metrics = [
        "Busload",
        "BusLoad Peak",
        "Frame Count",
        "Error Frame Count",
        "Warning",
        "Error Active",
        "Bus Off",
        "Load [%]",
        "Sync Break",
        "Rx Err Count",
    ]
    for can in range(1, 4):
        for metric in metrics:
            specials.append(f"BusStatistic::CAN{can}.{metric}")
    specials += [f"Engine Speed {i}" for i in range(20)]
    specials += [f"Vehicle Speed [{i}] kmph" for i in range(15)]
    specials += [f"Gateway::{i}.State A" for i in range(20)]
    specials += [f"Torque Request::{i}" for i in range(20)]
    assert len(specials) == N_SPECIAL_NAMES and len(set(specials)) == N_SPECIAL_NAMES
    assert all((" " in n) or ("::" in n) or ("." in n) for n in specials)
    uniques = specials + [f"Signal_{k:04d}" for k in range(N_UNIQUE_NAMES - N_SPECIAL_NAMES)]
    assert len(uniques) == N_UNIQUE_NAMES and len(set(uniques)) == N_UNIQUE_NAMES

    # Uniques round-robin over the 121 groups: every group has 7..8 unique names.
    by_group: list[list[str]] = [uniques[g::N_GROUPS] for g in range(N_GROUPS)]
    # 167 cross-CG duplicates: every group gets one, the first 46 get a second one.
    # Each duplicate is taken from another group so a group never repeats a name.
    for g in range(N_GROUPS):
        copies = 2 if g < N_DUPLICATE_NAMES - N_GROUPS else 1
        source = by_group[(g + 7) % N_GROUPS]
        wanted = source[:copies]
        assert not (set(wanted) & set(by_group[g]))
        by_group[g].extend(wanted)
    total = sum(len(names) for names in by_group)
    assert total == N_FIXED
    for names in by_group:
        assert len(names) == len(set(names))
    return by_group


def build_l439_like(path: Path) -> L439Fixture:
    """Write the deterministic synthetic fixture to *path* (usually ``*.mdf``)."""
    names_by_group = _build_name_layout()

    # ---- acq names: three groups share "BusStatistic" -> dedupe with _2 / _3 ----
    used: dict[str, int] = {}
    acq_names: list[str] = []
    message_names: list[str] = []
    for g in range(N_GROUPS):
        raw = "BusStatistic" if g in (0, 10, 20) else f"CG_{g:03d}"
        if raw not in used:
            used[raw] = 1
            acq_names.append(raw)
            message_names.append(raw)
        else:
            used[raw] += 1
            unique = f"{raw}_{used[raw]}"
            acq_names.append(raw)
            message_names.append(unique)
    assert len(set(message_names)) == N_GROUPS

    times = [r * 0.01 for r in range(N_RECORDS)]
    groups: list[L439Group] = []
    special_names: list[str] = []
    tabx_names: set[str] = set()
    flat_index = 0
    for g in range(N_GROUPS):
        signals: list[L439Signal] = []
        byte_off = 8  # first 8 bytes are the float64 master time
        for name in names_by_group[g]:
            i = flat_index
            flat_index += 1
            if i < NON_BYTE_SIGNALS:
                bit_count = NON_BYTE_BITS[i % len(NON_BYTE_BITS)]
                signed = i % 4 == 2
            else:
                bit_count = BYTE_BITS[(i - NON_BYTE_SIGNALS) % len(BYTE_BITS)]
                signed = i % 11 == 7
            is_tabx = (i % 4 == 0) or i in (1, 2, 3)
            raw: list[int] = []
            for r in range(N_RECORDS):
                if is_tabx:
                    span = 2 if bit_count == 1 else 3
                    raw.append((i + r) % span)
                else:
                    raw.append((i * 13 + r * 7 + 3) & ((1 << bit_count) - 1))
            byte_len = (bit_count + 7) // 8
            sig = L439Signal(
                name=name,
                bit_count=bit_count,
                byte_offset=byte_off,
                byte_len=byte_len,
                signed=signed,
                data_type=2 if signed else 0,
                enum_values=dict(TABX_TEXTS) if is_tabx else None,
                raw=raw,
            )
            signals.append(sig)
            byte_off += byte_len
            if is_tabx:
                tabx_names.add(name)
            if (" " in name) or ("::" in name) or ("." in name):
                special_names.append(name)
        groups.append(
            L439Group(
                acq_name=acq_names[g],
                message_name=message_names[g],
                signals=signals,
                record_size=byte_off,
                time_s=times,
            )
        )
    assert flat_index == N_FIXED
    assert sum(len(g.signals) for g in groups) == N_FIXED
    assert len(tabx_names) == N_TABX

    # duplicate names -> message names that carry them
    occurrences: dict[str, list[str]] = {}
    for g in groups:
        for s in g.signals:
            occurrences.setdefault(s.name, []).append(g.message_name)
    duplicate_names = {n: msgs for n, msgs in occurrences.items() if len(msgs) > 1}
    assert len(duplicate_names) == N_DUPLICATE_NAMES

    # ------------------------------------------------------------------ file
    buf = bytearray(64)
    buf[0:8] = b"MDF     "
    buf[8:16] = b"4.10    "
    buf[16:24] = b"L439LIKE"
    struct.pack_into("<H", buf, 28, 410)

    def align8() -> None:
        while len(buf) % 8 != 0:
            buf.append(0)

    def add_block(tag: bytes, links: list[int], data: bytes) -> int:
        align8()
        off = len(buf)
        length = 24 + len(links) * 8 + len(data)
        buf.extend(tag)
        buf.extend(struct.pack("<IQQ", 0, length, len(links)))
        for link in links:
            buf.extend(struct.pack("<Q", link))
        buf.extend(data)
        return off

    def patch_link(block_off: int, link_idx: int, target: int) -> None:
        struct.pack_into("<Q", buf, block_off + 24 + link_idx * 8, target)

    tx_cache: dict[str, int] = {}

    def add_tx(text: str) -> int:
        cached = tx_cache.get(text)
        if cached is None:
            cached = add_block(b"##TX", [], text.encode("utf-8") + b"\x00")
            tx_cache[text] = cached
        return cached

    def add_cc_tabx(texts: dict[int, str], default: str) -> int:
        # Reference implementation layout: cc_type=7, val_param_nr=len(texts),
        # link 0..3 = name/unit/comment/inverse, links 4.. = text refs, last = default.
        keys = sorted(texts)
        links = [0, 0, 0, 0] + [add_tx(texts[k]) for k in keys] + [add_tx(default)]
        data = bytearray(24 + len(keys) * 8)
        data[0] = 7
        struct.pack_into("<H", data, 6, len(keys))
        for idx, key in enumerate(keys):
            struct.pack_into("<d", data, 24 + idx * 8, float(key))
        return add_block(b"##CC", links, bytes(data))

    def make_cn(
        cn_type: int,
        sync_type: int,
        data_type: int,
        bit_off: int,
        byte_off: int,
        bit_cnt: int,
    ) -> bytes:
        # Full 72-byte CN parameter section (4B 4I 2B H 6d): type/sync/data type/
        # bit offset, byte offset, bit count, flags, invalidation bit, precision,
        # reserved, attachment count, min/max raw value and engineering limits.
        # Real MDF 4.10 writers always emit the full block; asammdf requires it.
        d = bytearray(72)
        d[0] = cn_type
        d[1] = sync_type
        d[2] = data_type
        d[3] = bit_off
        struct.pack_into("<IIII", d, 4, byte_off, bit_cnt, 0, 0)
        return bytes(d)

    # ---- HD: flags = 0, valid start_time_ns ----
    hd_data = bytearray(32)
    struct.pack_into("<QhhBBBB", hd_data, 0, START_NS, 0, 0, 0, 0, 0, 0)
    hd_off = add_block(b"##HD", [0, 0, 0, 0, 0, 0], bytes(hd_data))

    prev_dg = None
    for g_idx, group in enumerate(groups):
        # ---- raw records + deflate DZ (zip_type = 0, no transpose) ----
        raw = bytearray(group.record_size * N_RECORDS)
        for r in range(N_RECORDS):
            base = r * group.record_size
            struct.pack_into("<d", raw, base, group.time_s[r])
            for sig in group.signals:
                value = sig.raw[r] & ((1 << sig.bit_count) - 1)
                raw[base + sig.byte_offset : base + sig.byte_offset + sig.byte_len] = value.to_bytes(
                    sig.byte_len, "little"
                )
        comp = zlib.compress(bytes(raw), 6)
        dz_data = (
            b"DT" + bytes([0, 0]) + struct.pack("<IQQ", 0, len(raw), len(comp)) + comp
        )
        dz_off = add_block(b"##DZ", [], dz_data)

        # ---- CN chain (built in reverse so links[0] = next channel) ----
        first_cn = 0
        for sig in reversed(group.signals):
            cc_off = add_cc_tabx(sig.enum_values, TABX_DEFAULT) if sig.enum_values else 0
            cn_off = add_block(
                b"##CN",
                [first_cn, 0, add_tx(sig.name), 0, cc_off, 0, 0, 0],
                make_cn(0, 0, sig.data_type, 0, sig.byte_offset, sig.bit_count),
            )
            first_cn = cn_off
        # master time channel at the head of the chain
        first_cn = add_block(
            b"##CN",
            [first_cn, 0, add_tx("time"), 0, 0, 0, 0, 0],
            make_cn(2, 1, 4, 0, 0, 64),
        )

        cg_data = bytearray(32)
        struct.pack_into("<Q", cg_data, 0, 0)  # record_id
        struct.pack_into("<Q", cg_data, 8, N_RECORDS)  # cycle_count
        struct.pack_into("<I", cg_data, 24, group.record_size)  # data_bytes
        cg_off = add_block(
            b"##CG",
            [0, first_cn, add_tx(group.acq_name), 0, 0, 0],
            bytes(cg_data),
        )
        dg_off = add_block(b"##DG", [0, cg_off, dz_off, 0], b"\x00" * 8)
        assert buf[dg_off : dg_off + 4] == b"##DG"
        assert buf[dz_off : dz_off + 4] == b"##DZ"
        if prev_dg is None:
            patch_link(hd_off, 0, dg_off)
        else:
            patch_link(prev_dg, 0, dg_off)
        prev_dg = dg_off

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes(buf))

    fixture = L439Fixture(
        path=path,
        groups=groups,
        special_names=sorted(set(special_names)),
        tabx_names=tabx_names,
        duplicate_names=duplicate_names,
    )
    return fixture
