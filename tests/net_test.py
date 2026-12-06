#!/usr/bin/env python3
"""End-to-end test of the network MIDI path: controller -> socket -> bridge -> app, and back.

Runs the real Bridge against a mock LightCraft, with a NetMidiReceiver as its MIDI backend, and a
NetMidiSender on the "other machine" whose device is a fake port. Checks both directions: a CC from
the fake device reaches develop.set, and the app's value comes back as a CC on the device.
"""
from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))

from bridge import Bridge, Target  # noqa: E402
from netmidi import NetMidiReceiver, NetMidiSender  # noqa: E402
from mock_test import MockApp  # noqa: E402


class FakeDevice:
    """Stands in for the controller on the sending machine."""

    port_name = "fake-device"

    def __init__(self):
        self.q = []
        self.sent = []

    def push(self, msg):
        self.q.append(msg)

    def poll(self):
        return self.q.pop(0) if self.q else None

    def send_cc(self, channel, control, value):
        self.sent.append(("cc", channel, control, value))

    def send_note(self, channel, note, value):
        self.sent.append(("note", channel, note, value))

    def close(self):
        pass


def main() -> int:
    app = MockApp("develop")
    recv = NetMidiReceiver(0, "127.0.0.1")
    target = Target("lightcraft", {"host": "127.0.0.1", "port": app.port, "kind": "develop"})
    cfg = {"app": {"active": "lightcraft", "poll_ms": 50, "interaction_idle_s": 0.2},
           "apps": {"lightcraft": {"host": "127.0.0.1", "port": app.port, "kind": "develop"}},
           "bindings": [{"on": "cc", "number": 1, "channel": 11, "app": "lightcraft",
                         "control": "light.exposure", "takeover": True, "feedback": True,
                         "label": "Exposure"}]}
    bridge = Bridge(cfg, recv, {"lightcraft": target})
    threading.Thread(target=bridge.run, daemon=True).start()

    device = FakeDevice()
    sender = NetMidiSender("127.0.0.1", recv.port, device)
    time.sleep(0.4)

    ok = True

    def check(cond, label, detail=""):
        nonlocal ok
        print(("PASS  " if cond else "FAIL  ") + label + (f"   [{detail}]" if detail else ""))
        ok = ok and bool(cond)

    # controller -> network -> app
    device.push({"type": "control_change", "channel": 11, "control": 1, "value": 64})
    deadline = time.time() + 2.0
    while time.time() < deadline and not app.requests("develop.set"):
        sender.poll()
        time.sleep(0.01)
    sets = [r["params"]["params"]["values"]["light.exposure"] for r in app.requests("develop.set")]
    check(len(sets) == 1 and abs(sets[0] - 0.0394) < 0.01,
          "the knob travelled over the socket into develop.set", str(sets))

    # app -> network -> controller (LED ring)
    app.values["light.exposure"] = 2.5
    deadline = time.time() + 3.0
    while time.time() < deadline and ("cc", 11, 1, 95) not in device.sent:
        sender.poll()
        time.sleep(0.01)
    check(("cc", 11, 1, 95) in device.sent, "the app's value came back as a CC on the device",
          str(device.sent))

    # a second knob while the first is still around
    device.push({"type": "control_change", "channel": 11, "control": 1, "value": 95})
    deadline = time.time() + 2.0
    while time.time() < deadline and len(app.requests("develop.set")) < 2:
        sender.poll()
        time.sleep(0.01)
    check(len(app.requests("develop.set")) >= 2, "further messages keep flowing",
          str(len(app.requests("develop.set"))))

    bridge.stop_event.set()
    time.sleep(0.3)
    sender.close()
    recv.close()
    print()
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
