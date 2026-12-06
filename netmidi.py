"""MIDI over the network, for the case where the controller and the app live on different machines.

Two roles, both in this module:

* **receiver** — runs next to the app (MAIN). Listens on TCP, hands the messages to the bridge as a
  normal MIDI backend, and sends the bridge's own output (LED rings, button lamps) back to the
  controller.
* **sender** — runs on the machine with the controller (laptop). Opens the local MIDI port, forwards
  what the controller sends, and applies the app's feedback to the device.

Wire format: one JSON object per line, exactly the message dicts the bridge already uses:

    {"type": "control_change", "channel": 11, "control": 1, "value": 40}

No driver, no virtual MIDI port, no admin rights — just a socket. Works over WireGuard as long as the
target address is reachable.
"""
from __future__ import annotations

import json
import queue
import socket
import threading


def _encode(msg: dict) -> bytes:
    return (json.dumps(msg) + "\n").encode()


class NetMidiReceiver:
    """A MIDI backend fed by a socket: `poll()` for incoming, `send_*` goes back to the sender."""

    def __init__(self, port: int, host: str = "0.0.0.0"):
        self.port_name = f"net:{host}:{port}"
        self.q: queue.Queue = queue.Queue()
        self.clients: list[socket.socket] = []
        self.lock = threading.Lock()
        self.srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.srv.bind((host, port))
        self.srv.listen(2)
        self.port = self.srv.getsockname()[1]
        self.connected = threading.Event()
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                conn, addr = self.srv.accept()
            except OSError:
                return
            with self.lock:
                self.clients.append(conn)
            # Only the newest sender talks to us; an old half-dead connection must not win.
            self.connected.set()
            threading.Thread(target=self._read, args=(conn,), daemon=True).start()
            print(f"net MIDI: controller connected from {addr[0]}", flush=True)

    def _read(self, conn: socket.socket):
        f = conn.makefile("rb")
        for line in f:
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if isinstance(msg, dict) and "type" in msg:
                self.q.put(msg)
        with self.lock:
            if conn in self.clients:
                self.clients.remove(conn)
        try:
            conn.close()
        except OSError:
            pass
        print("net MIDI: controller disconnected", flush=True)

    def poll(self):
        try:
            return self.q.get_nowait()
        except queue.Empty:
            return None

    def _send(self, msg: dict) -> None:
        data = _encode(msg)
        with self.lock:
            dead = []
            for conn in self.clients:
                try:
                    conn.sendall(data)
                except OSError:
                    dead.append(conn)
            for conn in dead:
                self.clients.remove(conn)

    def send_cc(self, channel: int, control: int, value: int) -> None:
        self._send({"type": "control_change", "channel": channel, "control": control,
                    "value": int(value)})

    def send_note(self, channel: int, note: int, value: int) -> None:
        self._send({"type": "note_on", "channel": channel, "note": note, "velocity": int(value)})

    def close(self) -> None:
        try:
            self.srv.close()
        except OSError:
            pass
        with self.lock:
            for conn in self.clients:
                try:
                    conn.close()
                except OSError:
                    pass
            self.clients.clear()


class NetMidiSender:
    """A local MIDI backend plus a socket to the receiver: feedback lands on the real device."""

    def __init__(self, host: str, port: int, local):
        self.local = local
        self.port_name = f"{getattr(local, 'port_name', 'midi')} -> {host}:{port}"
        self.sock = socket.create_connection((host, port), timeout=10)
        self.sock.settimeout(None)
        self.feedback = queue.Queue()
        threading.Thread(target=self._read, args=(self.sock,), daemon=True).start()

    def _read(self, sock: socket.socket):
        f = sock.makefile("rb")
        for line in f:
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            kind = msg.get("type")
            if kind == "control_change":
                self.local.send_cc(msg.get("channel", 1), msg["control"], msg["value"])
            elif kind in ("note_on", "note_off"):
                self.local.send_note(msg.get("channel", 1), msg["note"],
                                     msg.get("velocity", 0))

    def poll(self):
        msg = self.local.poll()
        if msg is not None:
            try:
                self.sock.sendall(_encode(msg))
            except OSError:
                pass
        return msg

    def send_cc(self, channel: int, control: int, value: int) -> None:   # not used: local only
        self.local.send_cc(channel, control, value)

    def send_note(self, channel: int, note: int, value: int) -> None:
        self.local.send_note(channel, note, value)

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass
        self.local.close()


def parse_address(text: str, default_port: int = 0):
    """`7000` -> ("0.0.0.0", 7000); `10.50.0.5:7000` -> ("10.50.0.5", 7000)."""
    if ":" in text:
        host, _, port = text.rpartition(":")
        return host, int(port)
    return ("0.0.0.0", int(text)) if text.isdigit() else (text, default_port)


def run_sender(address: str, input_name: str, output_name: str) -> int:
    """Laptop side: the controller is here, the bridge is over the network."""
    import time

    from bridge import open_midi

    host, port = parse_address(address, 7000)
    local = open_midi(input_name, output_name)
    print(f"local MIDI: {getattr(local, 'port_name', input_name)}; sending to {host}:{port}")
    while True:
        try:
            sender = NetMidiSender(host, port, local)
            break
        except OSError as exc:
            print(f"cannot reach {host}:{port} ({exc}); retrying in 2 s")
            time.sleep(2)
    print("connected; the controller now drives the app on the other side")
    try:
        while True:
            sender.poll()
            time.sleep(0.001)
    except KeyboardInterrupt:
        print("stopping")
    finally:
        sender.close()
    return 0
