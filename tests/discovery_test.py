#!/usr/bin/env python3
"""Discovery + --check test: the app is found through its settings folder, not a hardcoded path.

Fakes the platform settings folder (XDG_CONFIG_HOME on Linux, APPDATA on Windows) with an
`agent-connection.json` that names a live port and a token file, exactly as PhotoCraft publishes it.
"""
from __future__ import annotations

import json
import os
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from bridge import Target, build_targets, check  # noqa: E402
from mock_test import MockApp  # noqa: E402

TOKEN = "b" * 64


class OneShot:
    """An app that answers engine.commands and auth, to be found by discovery."""

    def __init__(self, token=TOKEN, commands=17):
        self.token, self.commands = token, commands
        self.srv = socket.socket()
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(4)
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
            if req.get("method") == "auth":
                ok = (req.get("params") or {}).get("token") == self.token
                f.write((json.dumps({"id": req.get("id"), "ok": ok,
                                     "result": {"authenticated": ok}} if ok else
                                    {"id": req.get("id"), "ok": False,
                                     "error": "authentication required"}) + "\n").encode())
            else:
                f.write((json.dumps({"id": req.get("id"), "ok": True,
                                     "result": [{"id": f"cmd{i}"} for i in range(self.commands)]}
                                    ) + "\n").encode())
            f.flush()


def main() -> int:
    ok = True

    def report(cond, label, detail=""):
        nonlocal ok
        print(("PASS  " if cond else "FAIL  ") + label + (f"   [{detail}]" if detail else ""))
        ok = ok and bool(cond)

    with tempfile.TemporaryDirectory() as tmp:
        settings = Path(tmp) / "photocraft"       # Linux default: $XDG_CONFIG_HOME/photocraft
        settings.mkdir(parents=True)
        app = OneShot()
        token_file = settings / "agent-control.token"
        token_file.write_text(TOKEN)
        (settings / "agent-connection.json").write_text(json.dumps({
            "version": 1, "pid": os.getpid(), "port": app.port,
            "tokenFile": str(token_file), "app": "0.20.1", "port_note": "fake"}))

        os.environ["XDG_CONFIG_HOME"] = tmp
        cfg = {"app": {"active": "photocraft"},
               "apps": {"photocraft": {"kind": "commands"}}}   # no port, no token: all discovered
        targets = build_targets(cfg)
        t = targets["photocraft"]
        t.resolve()
        report(t.client.port == app.port, "port found in agent-connection.json", str(t.client.port))
        report(t.client.token == TOKEN, "token found through the tokenFile path")

        rc = check(cfg, targets)
        report(rc == 0, "--check exits 0 when the app answers", f"rc={rc}")

        # Now the dead-app case: the file names a port nothing listens on.
        probe = socket.socket()
        probe.bind(("127.0.0.1", 0))
        dead_port = probe.getsockname()[1]
        probe.close()
        (settings / "agent-connection.json").write_text(json.dumps({
            "version": 1, "pid": os.getpid(), "port": dead_port,
            "tokenFile": str(token_file), "app": "0.20.1"}))
        targets = build_targets(cfg)
        rc = check(cfg, targets)
        report(rc != 0, "--check exits non-zero when nothing listens on that port", f"rc={rc}")

        # And the case the user has: files absent entirely -> a clear MISSING line, not a traceback.
        for p in settings.iterdir():
            p.unlink()
        lines = build_targets(cfg)["photocraft"].describe()
        report(any("MISSING" in line and "agent-connection.json" in line for line in lines),
               "missing connection file is reported as MISSING", str(lines[1:3]))

        # A wrong explicit path must not stop discovery from trying the settings folder.
        os.environ["XDG_CONFIG_HOME"] = tmp
        (settings / "agent-connection.json").write_text(json.dumps({
            "version": 1, "pid": os.getpid(), "port": app.port, "tokenFile": str(token_file)}))
        t = Target("photocraft", {"kind": "commands",
                                  "connection_file": "Z:/nope/agent-connection.json"})
        t.resolve()
        report(t.client.port == app.port,
               "a stale connection_file falls back to the settings folder", str(t.client.port))
        report(t.warnings == [], "and leaves no warning behind", str(t.warnings))

    print()
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
