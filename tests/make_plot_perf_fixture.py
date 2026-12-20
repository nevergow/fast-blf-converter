"""Stream a deterministic synthetic BLF/DBC plot fixture.

Each tick spans 10 ms and emits six 8-byte classic CAN frames at fixed,
staggered offsets. The default 400,000 ticks cover 4,000 seconds. Signals
are signed little-endian 16-bit values with documented linear scaling. BLF
writer channels are zero based; the public DBC channel is one based.
"""
import argparse
import hashlib
import json
from pathlib import Path
import sys

import can

IDS = (0x180, 0x181, 0x182, 0x183, 0x184, 0x185)
SIGNALS = ("Voltage", "Current", "AuxVoltage", "AuxCurrent")
UNITS = ("V", "A", "V", "A")
PERIOD_US = 10_000
EPOCH_S = 1_704_067_200


def generate(out_dir, ticks=400_000):
    ticks = int(ticks)
    if not 10 <= ticks <= 400_000:
        raise ValueError("ticks must be in 10..400000")
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    blf, dbc, manifest = (out / name for name in ("plot_perf.blf", "plot_perf.dbc", "manifest.json"))
    if any(path.exists() for path in (blf, dbc, manifest)):
        raise FileExistsError("fixture output exists")

    catalog = []
    for cid in IDS:
        signals = []
        for index, name in enumerate(SIGNALS):
            signals.append({
                "name": name, "start_bit": 16 * index, "length": 16,
                "signed": True, "factor": 0.01 if index % 2 == 0 else 0.001,
                "offset": 0, "unit": UNITS[index],
            })
        catalog.append({"id": cid, "name": f"Message_{cid:03X}", "signals": signals})

    lines = ["VERSION \"1.0\"", "NS_ :", "BS_:", "BU_: Synthetic", ""]
    for message in catalog:
        lines.append(f"BO_ {message['id']} {message['name']}: 8 Synthetic")
        for index, signal in enumerate(message["signals"]):
            lines.append(
                f" SG_ {signal['name']} : {index * 16}|16@1- "
                f"({signal['factor']},0) [-327.68|327.67] \"{signal['unit']}\" Synthetic"
            )
    dbc.write_text("\n".join(lines) + "\n", encoding="ascii")

    # This table is the single source of truth for both encoded payloads and
    # the public oracle. Aux signals retain baseline values at every event.
    events = []
    for message in catalog:
        for signal in message["signals"][:2]:
            signal_index = SIGNALS.index(signal["name"])
            for kind, tick, raw in (
                ("max", (ticks // 5 if signal_index == 0 else 3 * ticks // 5), 30000),
                ("min", (2 * ticks // 5 if signal_index == 0 else 4 * ticks // 5), -30000),
            ):
                events.append({
                    "tick": tick, "message_id": message["id"],
                    "message": message["name"], "signal": signal["name"],
                    "word": signal_index, "kind": kind, "raw": raw,
                })
    event_values = {(event["tick"], event["message_id"], event["word"]): event["raw"] for event in events}

    with can.BLFWriter(str(blf)) as writer:
        for tick in range(ticks):
            for message_index, cid in enumerate(IDS):
                words = []
                for word in range(4):
                    baseline = ((tick * 17 + message_index * 997 + word * 313) % 12001) - 6000
                    words.append(event_values.get((tick, cid, word), baseline))
                data = b"".join((raw & 65535).to_bytes(2, "little") for raw in words)
                timestamp = EPOCH_S + (tick * PERIOD_US + message_index * PERIOD_US // 6) / 1_000_000
                writer.on_message_received(can.Message(
                    timestamp=timestamp, arbitration_id=cid, data=data,
                    channel=0, is_extended_id=False,
                ))

    def sha256(path):
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1 << 20), b""):
                digest.update(chunk)
        return digest.hexdigest()

    spikes = []
    for event in events:
        signal = next(s for m in catalog if m["id"] == event["message_id"] for s in m["signals"] if s["name"] == event["signal"])
        rel_us = event["tick"] * PERIOD_US + (event["message_id"] - IDS[0]) * PERIOD_US // 6
        spikes.append({
            "kind": event["kind"], "key": f"ch1/{event['message']}/{event['signal']}",
            "message": event["message"], "signal": event["signal"],
            "raw": event["raw"], "value": event["raw"] * signal["factor"],
            "unit": signal["unit"], "tick": event["tick"],
            "relative_us": rel_us, "min_neighbor_extent": 1,
        })
    first_us = 0
    last_us = (ticks - 1) * PERIOD_US + 5 * PERIOD_US // 6
    result = {
        "schema_version": 1, "epoch_utc_s": EPOCH_S, "ticks": ticks,
        "frame_count": ticks * len(IDS), "sample_period_us": PERIOD_US,
        "duration_us": last_us - first_us, "sample_extent_us": [first_us, last_us],
        "channels": [1], "input_channel": 0, "catalog": catalog,
        "spikes": spikes, "sha256": {"blf": sha256(blf), "dbc": sha256(dbc)},
    }
    manifest.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--ticks", type=int, default=400_000)
    args = parser.parse_args()
    try:
        print(json.dumps(generate(args.out_dir, args.ticks)))
    except Exception as error:
        print(str(error), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
