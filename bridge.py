#!/usr/bin/env python3
"""craft-midi-bridge - drive Craft apps (LightCraft, PhotoCraft, ...) from a MIDI controller.

The Craft apps ("storytold" suite) expose a JSON-lines control channel on loopback:
    {"id": 1, "method": "engine.execute", "params": {"command": "develop.set", "params": {...}}}
This bridge turns MIDI (e.g. a Behringer BCR2000) into those requests, sends values back to the
controller so LED rings follow the app, and switches between several apps from one controller
button (LightCraft, PhotoCraft, VectorCraft, FilmCraft, ...).

Run:  python bridge.py bcr2000.toml [--list-midi] [--debug]
"""
from __future__ import annotations

import argparse
import json
import math
import os
import socket
import sys
import threading
import time
import tomllib
from dataclasses import dataclass, field
from typing import Any

# ----------------------------------------------------------------------------- app link


class ControlError(RuntimeError):
    pass


class ControlClient:
    """One JSON-lines connection to a Craft app's control port."""

    def __init__(self, host: str, port: int, token: str = "", timeout: float = 10.0,
                 label: str = ""):
        self.host, self.port, self.token, self.timeout = host, port, token, timeout
        self.label = label or f"{host}:{port}"
        self.sock: socket.socket | None = None
        self.reader = None
        self.next_id = 1
        self.lock = threading.Lock()

    def connect(self) -> None:
        self.sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
        self.sock.settimeout(self.timeout)
        self.reader = self.sock.makefile("rb")
        if self.token:
            # PhotoCraft/FilmCraft: the first frame on a connection must authenticate.
            self._call("auth", {"token": self.token})

    def close(self) -> None:
        try:
            if self.reader:
                self.reader.close()
            if self.sock:
                self.sock.close()
        except OSError:
            pass
        self.sock = self.reader = None

    def _call(self, method: str, params: dict | None = None) -> Any:
        assert self.sock is not None and self.reader is not None
        rid = self.next_id
        self.next_id += 1
        req = {"id": rid, "method": method}
        if params is not None:
            req["params"] = params
        self.sock.sendall((json.dumps(req) + "\n").encode())
        while True:
            line = self.reader.readline()
            if not line:
                raise ConnectionError("control connection closed")
            try:
                reply = json.loads(line)
            except json.JSONDecodeError:
                raise ControlError(f"non-JSON reply: {line[:120]!r}")
            if reply.get("id") != rid:
                # Idle-timeout notice or a late reply from an earlier request; skip it.
                continue
            if not reply.get("ok", False):
                raise ControlError(reply.get("error", "unknown error"))
            return reply.get("result")

    def call(self, method: str, params: dict | None = None) -> Any:
        with self.lock:
            return self._call(method, params)

    # Convenience wrapper around engine.execute.
    def execute(self, command: str, params: dict | None = None) -> Any:
        return self.call("engine.execute", {"command": command, "params": params or {}})


def expand(path: str) -> str:
    return os.path.expanduser(os.path.expandvars(path))


def default_settings_dir(name: str) -> str:
    """The per-app settings folder, as the Craft apps resolve it (craft-libs app_dirs)."""
    app = name[:1].upper() + name[1:]
    if os.name == "nt":
        base = os.environ.get("APPDATA")
        return os.path.join(base, app) if base else ""
    if sys.platform == "darwin":
        return os.path.expanduser(f"~/Library/Application Support/{app}")
    xdg = os.environ.get("XDG_CONFIG_HOME")
    return os.path.join(xdg, name.lower()) if xdg else os.path.expanduser(
        f"~/.config/{name.lower()}")


class Target:
    """One app: how to reach it, and what it can answer."""

    def __init__(self, name: str, cfg: dict):
        self.name = name
        self.kind = cfg.get("kind", "develop")      # develop = answers develop.controls
        self.settings_dir = expand(cfg["settings_dir"]) if cfg.get("settings_dir") \
            else default_settings_dir(name)
        self.connection_file = expand(cfg.get("connection_file", ""))
        self.token_file = expand(cfg.get("token_file", ""))
        self.token = cfg.get("token", "")
        self.client = ControlClient(cfg.get("host", "127.0.0.1"), int(cfg.get("port", 0)),
                                    self.token, label=name)
        self.connected = False
        self.source = "config"
        self.warnings: list[str] = []

    def connection_paths(self) -> list[str]:
        paths = []
        if self.connection_file:
            paths.append(self.connection_file)
        if self.settings_dir:
            paths.append(os.path.join(self.settings_dir, "agent-connection.json"))
        return list(dict.fromkeys(paths))

    def token_paths(self) -> list[str]:
        paths = []
        if self.token_file:
            paths.append(self.token_file)
        if self.settings_dir:
            paths.append(os.path.join(self.settings_dir, "agent-control.token"))
        return list(dict.fromkeys(paths))

    def resolve(self) -> None:
        """Port and token may live in the app's own files (PhotoCraft/FilmCraft).

        Order: an explicit connection file, then `<settings>/agent-connection.json`, then the
        configured token file, then `<settings>/agent-control.token`, then a literal token.
        """
        for path in self.connection_paths():
            if not os.path.isfile(path):
                continue
            try:
                with open(path, "rb") as fh:
                    info = json.load(fh)
            except (OSError, ValueError) as exc:
                self.warnings.append(f"cannot read {path}: {exc}")
                continue
            port = int(info.get("port") or 0)
            if port:
                self.client.port = port
            self.source = f"{os.path.basename(path)}"
            token_file = info.get("tokenFile") or ""
            if token_file:
                self.token_file = expand(token_file)
            break
        if not self.token:
            for path in self.token_paths():
                if not os.path.isfile(path):
                    continue
                try:
                    with open(path, "rb") as fh:
                        self.token = fh.read().decode().strip()
                    break
                except OSError as exc:
                    self.warnings.append(f"cannot read token {path}: {exc}")
        self.client.token = self.token

    def describe(self) -> list[str]:
        """Diagnostics for --check: files first, but only those this app kind would have."""
        lines = [f"{self.name}  ({self.kind})"]
        lines.append(f"  settings folder : {self.settings_dir or '-'}")
        paths = self.connection_paths() + self.token_paths()
        for path in paths:
            exists = os.path.isfile(path)
            if self.kind == "develop" and not exists:
                continue          # LightCraft publishes nothing: a MISSING line would mislead
            size = os.path.getsize(path) if exists else None
            state = f"{size} bytes" if size is not None else "MISSING"
            lines.append(f"  {os.path.basename(path):22s}: {state}  {path}")
        if self.kind != "develop" and not any(os.path.isfile(p) for p in paths):
            lines.append("  note            : the app publishes these files only while it serves "
                         "agents; absent = the control server is off")
        return lines


# ----------------------------------------------------------------------------- MIDI


class MidiBackend:
    """Real ports via mido/python-rtmidi, or the fake one used by the tests."""

    def __init__(self, input_name: str = "", output_name: str = ""):
        try:
            import mido
        except ImportError as exc:  # pragma: no cover - real use only
            raise SystemExit("mido is not installed.  pip install mido python-rtmidi") from exc
        self.mido = mido
        self.input_name = input_name
        self.output_name = output_name
        try:
            names = mido.get_input_names()
            out_names = mido.get_output_names()
        except Exception as exc:
            raise SystemExit(
                f"cannot enumerate MIDI ports ({exc}).\n"
                "Is python-rtmidi installed?  pip install mido python-rtmidi"
            ) from exc
        match = [n for n in names if input_name.lower() in n.lower()] if input_name else names
        if not match:
            raise SystemExit(f"no MIDI input matching {input_name!r}; ports: {names}")
        try:
            self.inp = mido.open_input(match[0])
            omatch = [n for n in out_names
                      if output_name.lower() in n.lower()] if output_name else out_names
            self.out = mido.open_output(omatch[0]) if omatch else None
        except Exception as exc:
            raise SystemExit(f"cannot open MIDI port ({exc}); ports: {names}") from exc
        self.port_name = match[0]

    def poll(self):
        msg = self.inp.poll()
        if msg is None:
            return None
        out = {"type": msg.type, "channel": getattr(msg, "channel", 0) + 1}
        if msg.type == "control_change":
            out["control"] = msg.control
            out["value"] = msg.value
        elif msg.type in ("note_on", "note_off"):
            out["note"] = msg.note
            out["velocity"] = msg.velocity
            if msg.type == "note_on" and msg.velocity == 0:
                out["type"] = "note_off"
        elif msg.type == "pitchwheel":
            out["pitch"] = msg.pitch
        return out

    def send_cc(self, channel: int, control: int, value: int) -> None:
        if self.out is not None:
            self.out.send(self.mido.Message("control_change", channel=channel - 1,
                                            control=control,
                                            value=max(0, min(127, int(value)))))

    def send_note(self, channel: int, note: int, value: int) -> None:
        if self.out is not None:
            self.out.send(self.mido.Message("note_on", channel=channel - 1, note=note,
                                            velocity=max(0, min(127, int(value)))))

    def close(self) -> None:
        for port in (getattr(self, "inp", None), getattr(self, "out", None)):
            try:
                if port is not None:
                    port.close()
            except Exception:
                pass


class NullMidi:
    """A MIDI port that only exists in memory: used by tests and `--fake-midi`."""

    port_name = "null"

    def __init__(self):
        import queue as _q
        self.q = _q.Queue()
        self.sent: list[tuple] = []

    def push(self, msg: dict) -> None:
        self.q.put(msg)

    def poll(self):
        try:
            return self.q.get_nowait()
        except Exception:
            return None

    def send_cc(self, channel, control, value):
        self.sent.append(("cc", channel, control, value))

    def send_note(self, channel, note, value):
        self.sent.append(("note", channel, note, value))

    def close(self):
        pass


def open_midi(input_name: str = "", output_name: str = "", index=None, log=print):
    """mido/python-rtmidi when it is there, else the built-in winmm backend on Windows.

    `index` picks the device by position (0-based) instead of by name — handy when the system
    lists several entries with the same name and only one of them carries data.
    """
    try:
        import mido  # noqa: F401
    except ImportError:
        if os.name != "nt":
            raise SystemExit("mido is not installed.  pip install mido python-rtmidi")
        log("mido/python-rtmidi not installed: using the built-in winmm backend")
        from winmm_midi import WinMMBackend
        return WinMMBackend(input_name, output_name, input_index=index)
    return MidiBackend(input_name, output_name)


# ----------------------------------------------------------------------------- mapping


@dataclass
class Binding:
    # source
    on: str = "cc"                 # "cc" | "note" | "pitch"
    number: int = -1
    channel: int = 0               # 0 = any
    # target
    app: str = ""                  # "" = every app, else only while that app is active
    control: str = ""              # develop control id (LightCraft)
    command: str = ""              # app command id, or "app.switch"
    param: str = ""                # knob -> command: the field to set
    params: dict = field(default_factory=dict)
    min: float | None = None       # knob -> command: CC travel maps onto min..max
    max: float | None = None
    # behaviour
    mode: str = "absolute"         # absolute | nudge
    step: float | None = None
    encoding: str = "sign_magnitude"   # sign_magnitude | twos_complement | offset
    takeover: bool = True
    feedback: bool = True
    curve: str = ""                # "" | "kelvin": follow the app's non-linear track
    label: str = ""                # undo step label
    # runtime
    last_pos: float | None = None

    def matches(self, msg: dict) -> bool:
        if self.channel and msg.get("channel") != self.channel:
            return False
        if self.on == "cc":
            return msg["type"] == "control_change" and msg.get("control") == self.number
        if self.on == "note":
            return msg["type"] == "note_on" and msg.get("note") == self.number
        if self.on == "pitch":
            return msg["type"] == "pitchwheel"
        return False


def decode_relative(value: int, encoding: str) -> int:
    """Turn a 7-bit relative tick into +/- steps."""
    if encoding == "twos_complement":
        return value - 128 if value >= 64 else value
    if encoding == "offset":
        return value - 64
    # sign_magnitude (Behringer REL1 / Mackie): 1..63 up, 65..127 down by 64 - value
    if value == 0 or value == 64:
        return 0
    return value if value < 64 else -(value - 64)


KELVIN_CENTRE = 7000.0      # the frame LightCraft puts at the middle of the temperature track
KELVIN_KNEE = 1000.0


def kelvin_value_at(p: float, lo: float, hi: float) -> float:
    """Track position 0..1 -> Kelvin, the way LightCraft's own slider does it."""
    if hi <= KELVIN_CENTRE or KELVIN_CENTRE <= lo:
        return lo + (hi - lo) * p
    right = math.log(1.0 + (hi - KELVIN_CENTRE) / KELVIN_KNEE)
    if p >= 1.0:
        return hi
    if p > 0.5:
        return KELVIN_CENTRE + KELVIN_KNEE * (math.exp((2.0 * p - 1.0) * right) - 1.0)
    return lo + 2.0 * p * (KELVIN_CENTRE - lo)


def kelvin_position(v: float, lo: float, hi: float) -> float:
    """Kelvin -> track position 0..1 (the inverse, for LED feedback)."""
    if hi <= KELVIN_CENTRE or KELVIN_CENTRE <= lo:
        return (v - lo) / (hi - lo) if hi > lo else 0.0
    right = math.log(1.0 + (hi - KELVIN_CENTRE) / KELVIN_KNEE)
    if v > KELVIN_CENTRE:
        return 0.5 + 0.5 * math.log(1.0 + (v - KELVIN_CENTRE) / KELVIN_KNEE) / right
    return 0.5 * (v - lo) / (KELVIN_CENTRE - lo)


def knob_position(msg: dict) -> float:
    if msg["type"] == "pitchwheel":
        return (msg["pitch"] + 8192) / 16383 * 127.0
    return float(msg["value"])


# ----------------------------------------------------------------------------- bridge


class Bridge:
    def __init__(self, cfg: dict, midi: Any, targets: dict[str, Target], debug: bool = False):
        self.cfg = cfg
        self.midi = midi
        self.targets = targets
        self.debug = debug
        app = cfg.get("app", {})
        self.poll_ms = int(app.get("poll_ms", 200))
        self.interaction_idle = float(app.get("interaction_idle_s", 0.4))
        self.bindings = [Binding(**b) for b in cfg.get("bindings", [])]
        self.active = app.get("active") or next(iter(targets))
        if self.active not in targets:
            raise SystemExit(f"active app {self.active!r} is not one of {list(targets)}")
        self.meta: dict[str, dict] = {}
        self.values: dict[str, float] = {}
        self.active_control: str | None = None
        self.interaction_deadline = 0.0
        self.active_photo: Any = None
        self.last_feedback: dict[tuple[str, int], int] = {}
        self.app_leds: dict[int, int] = {}
        self._read_errors = 0
        self.stop_event = threading.Event()
        self.on_message = None      # mapui hooks here to see every incoming message

    # -- logging ------------------------------------------------------------
    def log(self, *a):
        print(*a, flush=True)

    def dbg(self, *a):
        if self.debug:
            print(*a, flush=True)

    def target(self) -> Target:
        return self.targets[self.active]

    def ensure(self) -> bool:
        """Connect to the active app if that has not happened yet."""
        t = self.target()
        if t.client.sock is not None:
            return True
        try:
            t.resolve()
            t.client.connect()
            t.connected = True
            self.log(f"connected to {t.name} at {t.client.host}:{t.client.port}")
            self.sync_app_leds()
            return True
        except (ConnectionError, OSError) as exc:
            t.connected = False
            t.client.close()
            self._read_errors += 1
            if self._read_errors in (1, 10, 100):
                self.log(f"{t.name} not reachable ({exc}); retrying")
            return False

    # -- switching apps -----------------------------------------------------
    def switch_to(self, name: str) -> None:
        if name not in self.targets:
            self.log(f"unknown app {name!r}; have {list(self.targets)}")
            return
        if name == self.active:
            return
        if self.active_control:
            self._end()
        old = self.target()
        old.client.close()
        old.connected = False
        self.active = name
        # Another app, other parameters: every knob has to re-acquire its value.
        for b in self.bindings:
            b.last_pos = None
        self.last_feedback.clear()
        self.meta, self.values, self.active_photo = {}, {}, None
        self._read_errors = 0
        self.sync_app_leds()
        self.log(f"app -> {name}")

    def sync_app_leds(self) -> None:
        """Light the button of the active app, darken the others (only on change)."""
        for b in self.bindings:
            if b.command != "app.switch" or b.on != "note":
                continue
            value = 127 if b.params.get("app") == self.active else 0
            if self.app_leds.get(b.number) == value:
                continue
            self.app_leds[b.number] = value
            self.midi.send_note(b.channel or 1, b.number, value)

    # -- app state ----------------------------------------------------------
    def refresh(self) -> bool:
        """Poll the active target: photo selection and control values."""
        t = self.target()
        if not self.ensure():
            return False
        try:
            if t.kind != "develop":
                return True
            state = t.client.execute("library.state")
            self.active_photo = (state or {}).get("selection", {}).get("active")
            if self.active_photo is None:
                self.values = {}
                return True
            controls = t.client.execute("develop.controls") or []
            self.meta = {c["id"]: c for c in controls}
            self.values = {c["id"]: float(c["value"]) for c in controls}
            self._read_errors = 0
            return True
        except (ConnectionError, OSError) as exc:
            was_connected = t.connected
            t.connected = False
            t.client.close()
            self._read_errors += 1
            if was_connected or self._read_errors in (1, 10, 100):
                self.log(f"{t.name} not reachable ({exc}); retrying")
            self.meta, self.values = {}, {}
            return False
        except ControlError as exc:
            self.dbg(f"{t.name} read failed:", exc)
            return False

    # -- MIDI -> app --------------------------------------------------------
    def handle(self, msg: dict) -> None:
        for b in self.bindings:
            if b.app and b.app != self.active:
                continue
            if not b.matches(msg):
                continue
            if b.command == "app.switch":
                if msg.get("velocity", 0) > 0:
                    self.switch_to(b.params.get("app", ""))
                return
            if b.command:
                if b.on == "note":
                    if msg.get("velocity", 0) > 0:
                        self.call_command(b.command, b.params)
                elif b.on == "pitch":
                    self.call_command(b.command, b.params)
                elif b.min is not None and b.max is not None:
                    self.knob_command(b, msg)
                elif msg.get("value", 0) > 0:
                    self.call_command(b.command, b.params)
                return
            if not b.control:
                return
            if b.mode == "nudge":
                self.nudge(b, msg)
            else:
                self.absolute(b, msg)
            return

    def call_command(self, command: str, params: dict) -> None:
        if not self.ensure():
            return
        try:
            self.target().client.execute(command, params)
            self.dbg(f"cmd {command} {params}")
        except (ControlError, ConnectionError, OSError) as exc:
            self.log(f"command {command} failed: {exc}")

    def knob_command(self, b: Binding, msg: dict) -> None:
        """Absolute knob -> one field of a command, for apps without develop controls."""
        pos = knob_position(msg)
        value = float(b.min) + (float(b.max) - float(b.min)) * (pos / 127.0)
        if b.step:
            value = round(value / float(b.step)) * float(b.step)
        payload = dict(b.params)
        payload[b.param or "value"] = round(value, 3)
        self.call_command(b.command, payload)

    def _begin(self, control: str) -> None:
        if not self.ensure():
            return
        if self.active_control != control:
            if self.active_control is not None:
                self._end()
            try:
                self.target().client.execute("develop.beginInteraction",
                                             {"label": self.label_for(control)})
            except (ControlError, ConnectionError, OSError) as exc:
                self.log("beginInteraction failed:", exc)
            self.active_control = control
        self.interaction_deadline = time.monotonic() + self.interaction_idle

    def label_for(self, control: str) -> str:
        for b in self.bindings:
            if b.control == control and b.label:
                return b.label
        return control

    def _end(self) -> None:
        try:
            self.target().client.execute("develop.endInteraction")
        except (ControlError, ConnectionError, OSError) as exc:
            self.log("endInteraction failed:", exc)
        self.active_control = None

    def tick_interaction(self) -> None:
        if self.active_control and time.monotonic() >= self.interaction_deadline:
            self._end()

    def absolute(self, b: Binding, msg: dict) -> None:
        meta = self.meta.get(b.control)
        if not meta:
            self.dbg("no metadata for", b.control)
            return
        pos = knob_position(msg)
        prev, b.last_pos = b.last_pos, pos
        lo, hi = float(meta["min"]), float(meta["max"])
        current = self.values.get(b.control, float(meta.get("default", lo)))
        current_pos = (current - lo) / (hi - lo) * 127.0 if hi > lo else 0.0

        if b.takeover:
            if prev is None:
                # The first message only acquires the knob's position: a knob sitting
                # somewhere else must not jump the slider.
                if abs(pos - current_pos) > max(2.0, 127.0 / 60):
                    return
            else:
                near = abs(pos - current_pos) <= max(2.0, 127.0 / 60)
                crossed = (prev - current_pos) * (pos - current_pos) <= 0
                if not (near or crossed):
                    return
        if b.curve == "kelvin":
            value = kelvin_value_at(pos / 127.0, lo, hi)
        else:
            value = lo + (hi - lo) * (pos / 127.0)
        self._begin(b.control)
        if not self.ensure():
            return
        try:
            self.target().client.execute("develop.set", {"values": {b.control: value}})
            self.values[b.control] = value
            self.last_feedback[(self.active, id(b))] = int(round(pos))
            self.dbg(f"set {b.control} = {value:.4f} (cc {int(pos)})")
        except (ControlError, ConnectionError, OSError) as exc:
            self.log(f"develop.set {b.control} failed: {exc}")

    def nudge(self, b: Binding, msg: dict) -> None:
        ticks = decode_relative(int(msg.get("value", 64)), b.encoding)
        if not ticks:
            return
        step = b.step if b.step is not None else (self.meta.get(b.control, {}).get("step") or 1)
        self._begin(b.control)
        if not self.ensure():
            return
        try:
            self.target().client.execute("develop.adjust",
                                         {"control": b.control, "delta": ticks * float(step)})
            self.dbg(f"adjust {b.control} by {ticks * float(step):+g}")
        except (ControlError, ConnectionError, OSError) as exc:
            self.log(f"develop.adjust {b.control} failed: {exc}")

    # -- app -> MIDI (LED rings) --------------------------------------------
    def send_feedback(self) -> None:
        if self.target().kind != "develop":
            return
        for b in self.bindings:
            if not (b.feedback and b.control and b.mode == "absolute"
                    and b.on in ("cc", "pitch")):
                continue
            if b.app and b.app != self.active:
                continue
            meta = self.meta.get(b.control)
            if not meta or b.control not in self.values:
                continue
            lo, hi = float(meta["min"]), float(meta["max"])
            if hi <= lo:
                continue
            if b.curve == "kelvin":
                cc = int(round(kelvin_position(self.values[b.control], lo, hi) * 127))
            else:
                cc = int(round((self.values[b.control] - lo) / (hi - lo) * 127))
            key = (self.active, id(b))
            if self.last_feedback.get(key) == cc:
                continue
            self.last_feedback[key] = cc
            ch = b.channel or 1
            if b.on == "cc":
                self.midi.send_cc(ch, b.number, cc)
            else:
                self.midi.send_cc(ch, 0, cc)   # pitch-bend feedback is device specific

    # -- main loop ----------------------------------------------------------
    def run(self) -> None:
        self.log(f"MIDI in: {getattr(self.midi, 'port_name', 'fake')}; "
                 f"{len(self.bindings)} bindings; apps: {', '.join(self.targets)}; "
                 f"active: {self.active}; polling every {self.poll_ms} ms")
        self.sync_app_leds()
        next_poll = 0.0
        try:
            while not self.stop_event.is_set():
                msg = self.midi.poll()
                while msg is not None:
                    self.dbg("midi:", msg)
                    if self.on_message is not None:
                        self.on_message(msg)
                    self.handle(msg)
                    msg = self.midi.poll()
                now = time.monotonic()
                self.tick_interaction()
                if now >= next_poll:
                    next_poll = now + self.poll_ms / 1000.0
                    if self.refresh():
                        self.send_feedback()
                time.sleep(0.001)
        except KeyboardInterrupt:
            self.log("stopping")
        finally:
            if self.active_control:
                self._end()
            for t in self.targets.values():
                t.client.close()
            self.midi.close()


# ----------------------------------------------------------------------------- entry


ALLOWED_KEYS = {"on", "number", "channel", "app", "control", "command", "param", "params",
                "min", "max", "mode", "step", "encoding", "takeover", "feedback", "curve",
                "label"}


def build_targets(cfg: dict) -> dict[str, Target]:
    targets: dict[str, Target] = {}
    for name, sub in (cfg.get("apps") or {}).items():
        targets[name] = Target(name, sub)
    if not targets:
        # Single-app config: [app] carries host/port/token itself.
        app = cfg.get("app", {})
        name = app.get("name", "app")
        targets[name] = Target(name, {k: app[k] for k in
                                      ("host", "port", "token", "token_file",
                                       "connection_file", "settings_dir", "kind")
                                      if k in app})
    return targets


def load_config(path: str) -> dict:
    with open(path, "rb") as fh:
        cfg = tomllib.load(fh)
    targets = build_targets(cfg)
    app = cfg.setdefault("app", {})
    if app.get("active") and app["active"] not in targets:
        raise SystemExit(f"[app] active = {app['active']!r} is not one of {list(targets)}")
    for i, b in enumerate(cfg.get("bindings", [])):
        unknown = set(b) - ALLOWED_KEYS
        if unknown:
            raise SystemExit(f"binding {i}: unknown key(s) {', '.join(sorted(unknown))}")
        b.setdefault("on", "cc")
        if b["on"] not in ("cc", "note", "pitch"):
            raise SystemExit(f"binding {i}: on must be cc, note or pitch")
        if b.get("app") and b["app"] not in targets:
            raise SystemExit(f"binding {i}: app = {b['app']!r} is not one of {list(targets)}")
        if not b.get("control") and not b.get("command"):
            raise SystemExit(f"binding {i}: needs control or command")
        if b.get("command") == "app.switch":
            if b["on"] != "note":
                raise SystemExit(f"binding {i}: app.switch must be on a note")
            if b.get("params", {}).get("app") not in targets:
                raise SystemExit(
                    f"binding {i}: app.switch needs params.app = one of {list(targets)}")
        if b.get("mode", "absolute") not in ("absolute", "nudge"):
            raise SystemExit(f"binding {i}: mode must be absolute or nudge")
        if b.get("encoding", "sign_magnitude") not in (
                "sign_magnitude", "twos_complement", "offset"):
            raise SystemExit(f"binding {i}: unknown encoding")
        if b.get("control") and b.get("app") and targets[b["app"]].kind != "develop":
            raise SystemExit(
                f"binding {i}: app {b['app']} has no develop controls; use command + param")
    return cfg


def check(cfg: dict, targets: dict[str, Target]) -> int:
    """--check: say what the files, the port and the app have to say, without MIDI."""
    ok = True
    for t in targets.values():
        print("\n".join(t.describe()))
        for w in t.warnings:
            print(f"  ! {w}")
        t.resolve()
        print(f"  endpoint        : {t.client.host}:{t.client.port} "
              f"(port from {t.source}; token {'yes' if t.client.token else 'no'})")
        try:
            t.client.connect()
        except Exception as exc:
            print(f"  connect         : FAILED - {exc}")
            print("                    the app is not serving that port: start it with "
                  "--control, or turn agents on in Preferences")
            ok = False
            continue
        try:
            if t.kind == "develop":
                state = t.client.execute("library.state")
                active = (state or {}).get("selection", {}).get("active")
                controls = t.client.execute("develop.controls") or []
                print(f"  connect         : ok; active photo {active}; "
                      f"{len(controls)} develop controls")
            else:
                cmds = t.client.call("engine.commands")
                if isinstance(cmds, dict):
                    n = len(cmds.get("commands") or cmds)
                else:
                    n = len(cmds or [])
                print(f"  connect         : ok; engine.commands -> {n} entries")
        except Exception as exc:
            print(f"  query           : FAILED - {exc}")
            ok = False
        finally:
            t.client.close()
            t.connected = False
    print("\nall targets answered" if ok else "\nsome targets did not answer")
    return 0 if ok else 1


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="MIDI controller <-> Craft app control channel")
    ap.add_argument("config", nargs="?", help="TOML map (see bcr2000.toml)")
    ap.add_argument("--list-midi", action="store_true", help="list MIDI ports and exit")
    ap.add_argument("--debug", action="store_true")
    ap.add_argument("--raw", action="store_true",
                    help="print every WinMM callback (winmm backend only)")
    ap.add_argument("--check", action="store_true",
                    help="probe the configured apps (files, port, auth) and exit")
    ap.add_argument("--map", action="store_true",
                    help="serve the mapping page on 127.0.0.1:8899 while running")
    ap.add_argument("--port", type=int, default=8899, help="mapping page port (with --map)")
    ap.add_argument("--fake-midi", action="store_true", help="no hardware: MIDI comes from the page")
    ap.add_argument("--accept-midi", metavar="[HOST:]PORT",
                    help="let a controller on another machine drive this bridge over TCP")
    ap.add_argument("--send-midi", metavar="HOST:PORT",
                    help="send this machine's controller to a bridge on another machine")
    ap.add_argument("--no-browser", action="store_true", help="do not open the mapping page")
    args = ap.parse_args(argv)

    if args.list_midi:
        try:
            import mido
        except ImportError:
            if os.name != "nt":
                print("mido is not installed:  pip install mido python-rtmidi")
                return 2
            from winmm_midi import list_inputs, list_outputs
            print("inputs :")
            for i, name in enumerate(list_inputs()):
                print(f"  {i}  {name}")
            print("outputs:")
            for i, name in enumerate(list_outputs()):
                print(f"  {i}  {name}")
            return 0
        try:
            print("inputs :", mido.get_input_names())
            print("outputs:", mido.get_output_names())
        except Exception as exc:
            print(f"cannot enumerate MIDI ports ({exc}); install python-rtmidi")
            return 2
        return 0

    if not args.config:
        ap.error("a TOML map is required (see bcr2000.toml)")
    cfg = load_config(args.config)
    midi_cfg = cfg.get("midi", {})
    if args.send_midi:
        import netmidi
        return netmidi.run_sender(args.send_midi, midi_cfg.get("input", ""),
                                  midi_cfg.get("output", ""))
    if args.check:
        return check(cfg, build_targets(cfg))
    if args.accept_midi:
        import netmidi
        host, port = netmidi.parse_address(args.accept_midi, 7000)
        midi = netmidi.NetMidiReceiver(port, host)
        print(f"waiting for a controller on {host}:{midi.port}")
    elif args.fake_midi:
        midi = NullMidi()
        print("fake MIDI: messages come from POST /api/simulate")
    else:
        midi = open_midi(midi_cfg.get("input", ""), midi_cfg.get("output", ""),
                         midi_cfg.get("input_index"))
    if args.raw:
        if hasattr(midi, "raw_sink"):
            midi.raw_sink = lambda m, p1, p2: print(f"   raw callback msg=0x{m:X} p1={p1} p2={p2}",
                                                    flush=True)
        else:
            print("--raw is only implemented for the winmm backend")
    bridge = Bridge(cfg, midi, build_targets(cfg), args.debug)
    if args.map:
        import mapui
        httpd = mapui.serve(bridge, args.config, args.port, args.fake_midi)
        url = f"http://127.0.0.1:{args.port}/"
        print(f"mapping page: {url}")
        if not args.no_browser:
            try:
                import webbrowser
                webbrowser.open(url)
            except Exception:
                pass
    bridge.run()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
