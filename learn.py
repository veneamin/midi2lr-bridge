#!/usr/bin/env python3
"""Learn the controller: print each control as you touch it, in the order you touch it.

Turn one encoder at a time (one click is enough) and press each button once; this writes the
sequence to a log, so the map can be built against the real CC/note numbers of your preset
instead of somebody else's.

    python learn.py                 # 5 minutes, writes learn.log next to this script
    python learn.py --seconds 120 --out D:\\work\\learn.log
"""
from __future__ import annotations

import argparse
import os
import sys
import time

def main() -> int:
    ap = argparse.ArgumentParser(description="Log CC/note numbers in the order you touch them")
    ap.add_argument("--input", default="",
                    help="substring of the MIDI input name (default: the first port found)")
    ap.add_argument("--seconds", type=float, default=300)
    ap.add_argument("--out", default=os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                  "learn.log"))
    args = ap.parse_args()

    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from bridge import open_midi

    midi = open_midi(args.input, args.input)
    log = open(args.out, "w", encoding="utf-8", buffering=1)
    log.write(f"# learning on {getattr(midi, 'port_name', args.input)} for {args.seconds:g}s\n")
    log.write("# turn each encoder one click, then press each button once\n")
    print(f"listening on {getattr(midi, 'port_name', args.input)} -> {args.out}")

    first_order: list[str] = []
    counts: dict[tuple, int] = {}
    start = time.time()
    try:
        while time.time() - start < args.seconds:
            msg = midi.poll()
            if msg is None:
                time.sleep(0.005)
                continue
            kind = msg["type"]
            if kind == "control_change":
                label = f"CC {msg['control']:3d}  ch{msg['channel']}  value {msg['value']:3d}"
                key = ("cc", msg["control"], msg["channel"])
            elif kind in ("note_on", "note_off"):
                if msg.get("velocity", 0) == 0:
                    continue
                label = f"NOTE {msg['note']:3d} ch{msg['channel']}  velocity {msg['velocity']}"
                key = ("note", msg["note"], msg["channel"])
            elif kind == "pitchwheel":
                label = f"PITCH ch{msg['channel']} {msg['pitch']}"
                key = ("pitch", 0, msg["channel"])
            else:
                continue
            if key not in counts:
                first_order.append(label)
                counts[key] = 0
            counts[key] += 1
            if counts[key] == 1:
                log.write(f"{time.time() - start:7.2f}s  {label}\n")
                print(f"{time.time() - start:7.2f}s  {label}", flush=True)
    except KeyboardInterrupt:
        pass
    finally:
        midi.close()
        log.write("\n# order of first touch\n")
        for i, label in enumerate(first_order, 1):
            log.write(f"{i:2d}. {label}\n")
        log.close()
    if not first_order:
        print("\nnothing arrived: the device is silent (mode? another program holding the port?)")
    print(f"\n{len(first_order)} distinct controls; see {args.out}")
    for i, label in enumerate(first_order, 1):
        print(f"{i:2d}. {label}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
