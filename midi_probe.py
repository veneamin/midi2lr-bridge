#!/usr/bin/env python3
"""Say out loud what the controller sends: every message, live, on the console.

Use it when the mapping page stays empty. It also reports the device open itself, so silence
means "the device is not sending", not "the bridge is broken".

    .\\.venv\\Scripts\\python.exe midi_probe.py            # first port, 60 s
    .\\.venv\\Scripts\\python.exe midi_probe.py --seconds 300 --input "MINI"
"""
from __future__ import annotations

import argparse
import os
import sys
import time


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", default="", help="substring of the device name (default: first)")
    ap.add_argument("--seconds", type=float, default=60)
    ap.add_argument("--raw", action="store_true",
                    help="print every WinMM callback, even messages we do not parse")
    ap.add_argument("--blink", action="store_true",
                    help="also send CC 1..8 to the device: do its LEDs react?")
    args = ap.parse_args()

    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from bridge import open_midi, NullMidi  # noqa: F401

    name = args.input
    if not name:
        try:
            from winmm_midi import list_inputs
            ports = list_inputs()
            name = ports[0] if ports else ""
        except Exception:
            name = ""
    midi = open_midi(name, name)
    print(f"opened: {getattr(midi, 'port_name', '?')}  (backend {type(midi).__name__})")
    print("touch the controller now: knobs, buttons, fader. Ctrl+C stops early.\n")
    if args.raw:
        def sink(msg, p1, p2):
            print(f"   raw callback msg=0x{msg:X} p1={p1} p2={p2}", flush=True)
        if hasattr(midi, "raw_sink"):
            midi.raw_sink = sink
        else:
            print("--raw is only implemented for the winmm backend")
    if args.blink:
        for i in range(1, 9):
            midi.send_cc(1, i, 127)
        for note in range(36, 44):
            midi.send_note(1, note, 127)
        print("sent CC 1..8 = 127 and notes 36..43: do the rings/buttons light up?\n")
    start = time.time()
    n = 0
    try:
        while time.time() - start < args.seconds:
            msg = midi.poll()
            if msg is None:
                time.sleep(0.002)
                continue
            n += 1
            print(f"{time.time() - start:7.2f}s  {msg}", flush=True)
    except KeyboardInterrupt:
        print("\ninterrupted")
    finally:
        midi.close()
    print(f"backend callbacks: {getattr(midi, 'callbacks', 'n/a')}")
    if n == 0:
        print("\nnothing arrived in %.0f s. The device is silent: check the mode "
              "(MC vs Standard) and that nothing else holds the port." % args.seconds)
    else:
        print(f"\n{n} messages.")
    return 0 if n else 2


if __name__ == "__main__":
    sys.exit(main())
