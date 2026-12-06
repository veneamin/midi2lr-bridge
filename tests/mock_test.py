#!/usr/bin/env python3
"""End-to-end test of bridge.py against mock Craft control servers and a fake MIDI port.

Two servers stand in for LightCraft (`develop` target, open on loopback) and PhotoCraft
(`commands` target, requires the auth frame). The real bridge loop runs over real TCP; the
assertions read what each server actually received, so the protocol shape, takeover, relative
decoding, undo grouping, LED feedback and app switching are all exercised.
"""
from __future__ import annotations

import json
import socket
import threading
import time
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bridge import Bridge, Target  # noqa: E402

TOKEN = "a" * 64


class MockApp:
    """LightCraft-shaped (`develop`) or PhotoCraft-shaped (`commands`) control server."""

    def __init__(self, kind="develop", token=""):
        self.kind = kind
        self.token = token
        self.values = {"light.exposure": 0.0, "wb.temp": 6500.0}
        self.controls = {
            "light.exposure": dict(min=-5.0, max=5.0, step=0.01, default=0.0),
            "wb.temp": dict(min=2000.0, max=12000.0, step=1.0, default=6500.0),
        }
        self.log: list[dict] = []
        self.authed = False
        self.closed = threading.Event()
        self.srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(1)
        self.port = self.srv.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                conn, _ = self.srv.accept()
            except OSError:
                return
            threading.Thread(target=self._handle, args=(conn,), daemon=True).start()

    def _handle(self, conn):
        f = conn.makefile("rwb")
        for line in f:
            req = json.loads(line)
            self.log.append(req)
            ok, result = self._dispatch(req)
            f.write((json.dumps({"id": req.get("id"), "ok": ok, "result": result}) + "\n").encode())
            f.flush()
        self.closed.set()

    def _dispatch(self, req: dict):
        method, params = req.get("method"), req.get("params") or {}
        if method == "auth":
            if params.get("token") != self.token:
                return False, "authentication required"
            self.authed = True
            return True, {"authenticated": True}
        if self.token and not self.authed:
            return False, "authentication required"
        if method != "engine.execute":
            return True, None
        cmd, p = params.get("command"), params.get("params") or {}
        if cmd == "library.state":
            return True, {"selection": {"ids": [7], "active": 7}}
        if cmd == "develop.controls":
            return True, [{"id": k, "label": k, "section": k.split(".")[0],
                           "value": self.values[k], "track": None, "decimals": 2, **v}
                          for k, v in self.controls.items()]
        if cmd == "develop.set":
            self.values.update(p["values"])
            return True, None
        if cmd == "develop.adjust":
            self.values[p["control"]] += p["delta"]
            return True, None
        return True, None

    def requests(self, command=None):
        out = [r for r in self.log if r.get("method") == "engine.execute"]
        if command:
            out = [r for r in out if r["params"].get("command") == command]
        return out

    def payloads(self, command):
        return [r["params"]["params"] for r in self.requests(command)]


class FakeMidi:
    """Scheduled MIDI messages, and a record of what the bridge sent back."""

    def __init__(self, schedule):
        self.t0 = time.monotonic()
        self.schedule = sorted(schedule, key=lambda s: s[0])
        self.sent = []          # (channel, number, value) for CC and notes alike
        self.port_name = "fake"

    def poll(self):
        if not self.schedule:
            return None
        due, msg = self.schedule[0]
        if time.monotonic() - self.t0 >= due:
            self.schedule.pop(0)
            return msg
        return None

    def send_cc(self, channel, control, value):
        self.sent.append(("cc", control, value))

    def send_note(self, channel, note, value):
        self.sent.append(("note", note, value))

    def close(self):
        pass


def cc(number, value, channel=1):
    return {"type": "control_change", "channel": channel, "control": number, "value": value}


def note(number, velocity=127, channel=1):
    return {"type": "note_on", "channel": channel, "note": number, "velocity": velocity}


def cfg(light_port, photo_port):
    return {
        "app": {"active": "lightcraft", "poll_ms": 50, "interaction_idle_s": 0.25},
        "apps": {
            "lightcraft": {"host": "127.0.0.1", "port": light_port, "kind": "develop"},
            "photocraft": {"host": "127.0.0.1", "port": photo_port, "kind": "commands",
                           "token": TOKEN},
        },
        "bindings": [
            {"on": "cc", "number": 1, "app": "lightcraft", "control": "light.exposure",
             "mode": "absolute", "takeover": True, "feedback": True, "label": "Exposure"},
            {"on": "cc", "number": 9, "app": "lightcraft", "control": "wb.temp",
             "mode": "nudge", "encoding": "sign_magnitude", "step": 50, "label": "Temp"},
            {"on": "note", "number": 37, "app": "lightcraft", "command": "photo.rate",
             "params": {"rating": 5}},
            # same knob, other app: absolute knob -> one field of a command
            {"on": "cc", "number": 1, "app": "photocraft", "command": "ui.set",
             "param": "brushSize", "min": 1, "max": 2500, "feedback": False},
            {"on": "note", "number": 37, "app": "photocraft", "command": "edit.undo"},
            {"on": "note", "number": 44, "command": "app.switch",
             "params": {"app": "photocraft"}},
            {"on": "note", "number": 45, "command": "app.switch",
             "params": {"app": "lightcraft"}},
        ],
    }


def main() -> int:
    light = MockApp("develop")
    photo = MockApp("commands", token=TOKEN)
    midi = FakeMidi([
        (0.30, cc(1, 120)),    # far from the value -> takeover blocks it
        (0.45, cc(1, 64)),     # reaches the value -> applies
        (0.55, note(37)),      # photo.rate in LightCraft
        (0.60, cc(9, 1)),      # +1 tick -> wb.temp +50
        (0.65, cc(9, 65)),     # -1 tick (BCR2000 REL1) -> wb.temp -50
        (0.70, note(44)),      # switch to PhotoCraft
        (0.90, cc(1, 127)),    # the same knob now sets brushSize
        (1.00, note(37)),      # edit.undo in PhotoCraft
        (1.10, note(45)),      # back to LightCraft
        (1.45, cc(1, 95)),     # knob re-acquires and works in LightCraft again
    ])
    targets = {
        "lightcraft": Target("lightcraft", {"host": "127.0.0.1", "port": light.port}),
        "photocraft": Target("photocraft", {"host": "127.0.0.1", "port": photo.port,
                                            "kind": "commands", "token": TOKEN}),
    }
    bridge = Bridge(cfg(light.port, photo.port), midi, targets)
    th = threading.Thread(target=bridge.run, daemon=True)
    th.start()

    time.sleep(1.30)
    light.values["light.exposure"] = 2.5      # GUI edit: the ring must follow
    time.sleep(0.40)
    bridge.stop_event.set()
    th.join(timeout=2)

    ok = True

    def check(cond, label, detail=""):
        nonlocal ok
        print(("PASS  " if cond else "FAIL  ") + label + (f"   [{detail}]" if detail else ""))
        ok = ok and bool(cond)

    sets = light.payloads("develop.set")
    values = [round(p["values"]["light.exposure"], 3) for p in sets]
    check(len(values) == 2 and abs(values[0] - 0.039) < 0.01 and abs(values[1] - 2.48) < 0.01,
          "takeover blocks the far CC, then 64 -> ~0.04 and 95 -> ~2.48", str(values))
    check(len(sets) >= 1, "LightCraft received develop.set", str(len(sets)))
    deltas = [p["delta"] for p in light.payloads("develop.adjust")]
    check(deltas == [50.0, -50.0], "sign_magnitude decoding gives +50 then -50", str(deltas))
    begins = [p["label"] for p in light.payloads("develop.beginInteraction")]
    check(begins.count("Exposure") == 2 and begins.count("Temp") == 1,
          "one interaction per control per gesture (a new one after the switch)",
          str(begins))
    check([p["rating"] for p in light.payloads("photo.rate")] == [5],
          "LightCraft note ran photo.rate {rating: 5}")

    # --- PhotoCraft side
    check([r["params"]["token"] for r in photo.log if r.get("method") == "auth"] == [TOKEN],
          "PhotoCraft got the token on the first frame")
    brush = [p.get("brushSize") for p in photo.payloads("ui.set")]
    check(brush == [2500.0], "the same knob set PhotoCraft brushSize to its max", str(brush))
    check(photo.requests("edit.undo"), "note 37 ran edit.undo in PhotoCraft")
    check(not photo.requests("develop.set") and not photo.requests("photo.rate"),
          "no LightCraft command leaked into PhotoCraft")
    check(not any(c == "ui.set" for c in
                  (r["params"].get("command") for r in light.requests())),
          "no PhotoCraft command leaked into LightCraft")

    notes = [(n, v) for (kind, n, v) in midi.sent if kind == "note"]
    check(notes == [(44, 0), (45, 127), (44, 127), (45, 0), (44, 0), (45, 127)],
          "app buttons light up exactly when their app is active (no repeats)", str(notes))
    rings = [v for (kind, n, v) in midi.sent if kind == "cc" and n == 1]
    check(rings and rings[0] == 64 and 95 in rings,
          "ring follows the knob and then the GUI edit (64 -> 95)", str(rings))
    print("\nrequests: lightcraft", len(light.log), "photocraft", len(photo.log))
    print("MIDI sent back:", midi.sent)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
