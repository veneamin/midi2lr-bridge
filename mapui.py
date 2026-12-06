#!/usr/bin/env python3
"""Mapping UI for the bridge: turn a knob, it appears in the page, pick what it should do.

Serves a small page on 127.0.0.1:8899 while the bridge is running (`bridge.py ... --map`), so
MIDI, the map and the app stay in one process — no second program competing for the port.

    python bridge.py bcr2000.toml --map          # then open http://127.0.0.1:8899
"""
from __future__ import annotations

import html
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from bridge import Binding

PAGE = """<!doctype html>
<html lang="ru"><head><meta charset="utf-8"><title>Craft MIDI map</title>
<style>
 body{background:#1b1b1f;color:#e6e6ea;font:14px/1.45 system-ui,Segoe UI,sans-serif;margin:24px}
 h1{font-size:18px;margin:0 0 4px} .hint{color:#9a9aa5;margin:0 0 18px}
 table{border-collapse:collapse;width:100%;max-width:1100px}
 th,td{text-align:left;padding:6px 10px;border-bottom:1px solid #2c2c33;vertical-align:middle}
 th{color:#9a9aa5;font-weight:600;font-size:12px;text-transform:uppercase;letter-spacing:.04em}
 tr.new td{background:#23232a}
 select{background:#26262d;color:#e6e6ea;border:1px solid #3a3a44;border-radius:6px;padding:5px 8px;min-width:320px}
 button{background:#2f6df6;border:0;color:#fff;border-radius:6px;padding:6px 12px;cursor:pointer}
 button.ghost{background:#33333c} button.x{background:transparent;color:#9a9aa5;font-size:16px}
 .key{font-family:ui-monospace,Consolas,monospace;color:#8ad0ff}
 .ok{color:#7ad17a} .err{color:#f07a7a} .muted{color:#6e6e78}
</style></head><body>
<h1>Craft MIDI map</h1>
<p class="hint">Крути ручку или жми кнопку — контрол появится в таблице. Выбери, что он делает,
и нажми «Сохранить карту». Изменения применяются сразу, без перезапуска.</p>
<table><thead><tr><th>Контрол</th><th>Назначение</th><th></th></tr></thead>
<tbody id="rows"></tbody></table>
<p><button onclick="save()">Сохранить карту</button>
<button class="ghost" onclick="load()">Обновить</button>
<span id="status" class="muted"></span></p>
<script>
let catalog = {}, state = {};
const key = r => r.key;
async function boot() {
  catalog = await (await fetch('/api/catalog')).json();
  await load();
  setInterval(load, 700);
}
async function load() {
  state = await (await fetch('/api/state')).json();
  const rows = document.getElementById('rows');
  const seen = state.seen, bound = state.bindings;
  const keys = [...new Set([...bound.map(b => b.key), ...seen.map(s => s.key)])];
  rows.innerHTML = '';
  for (const k of keys) {
    const s = seen.find(x => x.key === k) || {};
    const b = bound.find(x => x.key === k);
    const tr = document.createElement('tr');
    if (!b && s.first) tr.className = 'new';
    const td1 = document.createElement('td');
    td1.innerHTML = '<span class="key">' + esc(s.label || k) + '</span>' +
                    (s.count > 1 ? ' <span class="muted">×' + s.count + '</span>' : '');
    const td2 = document.createElement('td');
    td2.appendChild(selectFor(k, b ? b.target : ''));
    const td3 = document.createElement('td');
    if (b) { const x = document.createElement('button'); x.className = 'x'; x.textContent = '×';
             x.title = 'убрать'; x.onclick = () => unassign(k); td3.appendChild(x); }
    tr.append(td1, td2, td3); rows.appendChild(tr);
  }
  if (!keys.length) rows.innerHTML = '<tr><td colspan="3" class="muted">Пока ничего не крутили.</td></tr>';
}
function selectFor(k, current) {
  const sel = document.createElement('select');
  const none = document.createElement('option');
  none.value = ''; none.textContent = '— не назначено —'; sel.appendChild(none);
  for (const [group, items] of Object.entries(catalog)) {
    const og = document.createElement('optgroup'); og.label = group;
    for (const it of items) {
      const o = document.createElement('option');
      o.value = it.target; o.textContent = it.label; o.selected = (it.target === current);
      og.appendChild(o);
    }
    sel.appendChild(og);
  }
  sel.onchange = () => assign(k, sel.value);
  return sel;
}
async function assign(k, target) {
  if (!target) return unassign(k);
  const r = await fetch('/api/assign', {method: 'POST', headers: {'Content-Type': 'application/json'},
                                        body: JSON.stringify({key: k, target})});
  status(await r.json()); load();
}
async function unassign(k) {
  const r = await fetch('/api/unassign', {method: 'POST', headers: {'Content-Type': 'application/json'},
                                          body: JSON.stringify({key: k})});
  status(await r.json()); load();
}
async function save() {
  const r = await fetch('/api/save', {method: 'POST'});
  status(await r.json());
}
function status(j) {
  const el = document.getElementById('status');
  el.className = j.ok ? 'ok' : 'err';
  el.textContent = j.message || (j.ok ? 'ok' : 'ошибка');
}
function esc(s){return s.replace(/[&<>]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]));}
boot();
</script></body></html>
"""


def key_of(msg: dict) -> str:
    kind = msg["type"]
    ch = msg.get("channel", 1)
    if kind == "control_change":
        return f"cc:{ch}:{msg['control']}"
    if kind in ("note_on", "note_off"):
        return f"note:{ch}:{msg['note']}"
    return f"pitch:{ch}"


def label_of(key: str) -> str:
    kind, _ch, num = key.split(":")
    return {"cc": "CC ", "note": "NOTE ", "pitch": "PITCH "}[kind] + str(num)


def binding_from_target(key: str, target: str) -> Binding:
    """`cc:1:85` + `develop:light.exposure` -> a Binding."""
    kind, ch, num = key.split(":")
    src = {"on": "cc" if kind == "cc" else ("note" if kind == "note" else "pitch"),
           "number": int(num), "channel": int(ch)}
    parts = target.split(":")
    head = parts[0]
    if head == "develop":
        curve = "kelvin" if len(parts) > 2 and parts[2] == "kelvin" else ""
        return Binding(**src, control=parts[1], mode="absolute", takeover=True,
                       feedback=True, curve=curve, label=parts[1])
    if head == "nudge":
        return Binding(**src, control=parts[1], mode="nudge", encoding="sign_magnitude",
                       step=float(parts[2]) if len(parts) > 2 else None, label=parts[1])
    if head == "cmd":
        cmd = parts[1]
        params = json.loads(parts[2]) if len(parts) > 2 else {}
        return Binding(**src, command=cmd, params=params)
    if head == "field":
        app, cmd, field, lo, hi = parts[1], parts[2], parts[3], float(parts[4]), float(parts[5])
        return Binding(**src, app=app, command=cmd, param=field, min=lo, max=hi, feedback=False)
    if head == "switch":
        return Binding(**src, command="app.switch", params={"app": parts[1]})
    raise ValueError(f"unknown target {target!r}")


def target_of(b: Binding) -> str:
    if b.command == "app.switch":
        return f"switch:{b.params.get('app', '')}"
    if b.control and b.mode == "nudge":
        return f"nudge:{b.control}:{b.step or ''}"
    if b.control:
        return f"develop:{b.control}" + (":kelvin" if b.curve == "kelvin" else "")
    if b.param and b.min is not None:
        return f"field:{b.app}:{b.command}:{b.param}:{b.min}:{b.max}"
    if b.command:
        return f"cmd:{b.command}" + (f":{json.dumps(b.params)}" if b.params else "")
    return ""


def binding_key(b: Binding) -> str:
    kind = {"cc": "cc", "note": "note", "pitch": "pitch"}[b.on]
    return f"{kind}:{b.channel or 1}:{b.number}"


def toml_escape(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def dump_config(cfg: dict, bindings: list[Binding], apps: dict) -> str:
    """Rewrite the map file: the app/midi sections as they are, bindings from the live list."""
    out = ["# craft-midi-bridge map — rewritten by the mapping UI"]
    app, midi = cfg.get("app", {}), cfg.get("midi", {})
    out.append("\n[app]")
    for k, v in app.items():
        if isinstance(v, (int, float)):
            out.append(f"{k} = {v}")
        else:
            out.append(f"{k} = {toml_escape(str(v))}")
    if midi:
        out.append("\n[midi]")
        for k, v in midi.items():
            out.append(f"{k} = {toml_escape(str(v))}")
    for name, sub in apps.items():
        out.append(f"\n[apps.{name}]")
        for k, v in sub.items():
            if isinstance(v, bool):
                out.append(f"{k} = {'true' if v else 'false'}")
            elif isinstance(v, (int, float)):
                out.append(f"{k} = {v}")
            else:
                out.append(f"{k} = {toml_escape(str(v))}")
    for b in bindings:
        out.append("\n[[bindings]]")
        out.append(f'on = "{b.on}"')
        out.append(f"number = {b.number}")
        if b.channel:
            out.append(f"channel = {b.channel}")
        if b.app:
            out.append(f'app = "{b.app}"')
        if b.control:
            out.append(f'control = "{b.control}"')
        if b.command:
            out.append(f'command = "{b.command}"')
        if b.param:
            out.append(f'param = "{b.param}"')
        if b.params:
            params = ", ".join(f"{k} = {json.dumps(v)}" for k, v in b.params.items())
            out.append(f"params = {{ {params} }}")
        if b.min is not None and b.max is not None:
            out.append(f"min = {b.min}\nmax = {b.max}")
        if b.mode != "absolute":
            out.append(f'mode = "{b.mode}"')
        if b.step is not None:
            out.append(f"step = {b.step}")
        if b.mode == "nudge":
            out.append(f'encoding = "{b.encoding}"')
        if not b.takeover:
            out.append("takeover = false")
        if not b.feedback:
            out.append("feedback = false")
        if b.curve:
            out.append(f'curve = "{b.curve}"')
        if b.label:
            out.append(f'label = {toml_escape(b.label)}')
    return "\n".join(out) + "\n"


class Learner:
    """Wraps the running bridge: records unknown controls, serves the page."""

    def __init__(self, bridge, config_path: str, fake: bool = False):
        self.bridge = bridge
        self.config_path = config_path
        self.fake = fake
        self.seen: dict[str, dict] = {}
        self.lock = threading.Lock()

    def record(self, msg: dict) -> None:
        key = key_of(msg)
        with self.lock:
            entry = self.seen.setdefault(key, {"key": key, "label": label_of(key),
                                               "count": 0, "first": True})
            entry["count"] += 1
            entry["first"] = entry["count"] == 1
            entry["last"] = msg

    # -- state for the page -------------------------------------------------
    def state(self) -> dict:
        b = self.bridge
        with self.lock:
            seen = [{"key": e["key"], "label": e["label"], "count": e["count"],
                     "first": e["first"]} for e in self.seen.values()]
        bindings = [{"key": binding_key(x), "target": target_of(x),
                     "label": x.label or x.control or x.command} for x in b.bindings]
        return {"seen": seen, "bindings": bindings, "active": b.active,
                "apps": list(b.targets)}

    def catalog(self) -> dict:
        groups: dict[str, list[dict]] = {}
        controls = self._develop_controls()
        by_section: dict[str, list[dict]] = {}
        for c in controls:
            by_section.setdefault(c.get("section", "Develop"), []).append(c)
        for section, items in by_section.items():
            groups[f"LightCraft · {section}"] = [
                {"target": f"develop:{c['id']}", "label": f"{c['label']}  ({c['id']})"}
                for c in items]
        groups["LightCraft · команды"] = [
            {"target": "cmd:photo.rate:{\"rating\": 0}", "label": "Рейтинг 0"},
            {"target": "cmd:photo.rate:{\"rating\": 3}", "label": "Рейтинг 3"},
            {"target": "cmd:photo.rate:{\"rating\": 5}", "label": "Рейтинг 5"},
            {"target": "cmd:library.next", "label": "Следующее фото"},
            {"target": "cmd:library.previous", "label": "Предыдущее фото"},
            {"target": "cmd:develop.auto", "label": "Auto Settings"},
            {"target": "cmd:edit.undo", "label": "Undo"},
            {"target": "cmd:edit.redo", "label": "Redo"},
        ]
        groups["LightCraft · относительные"] = [
            {"target": f"nudge:{cid}:{step}", "label": f"{cid} — по {step} за щелчок"}
            for cid, step in (("wb.temp", 50), ("wb.tint", 1), ("light.exposure", 0.01))]
        groups["LightCraft · нелинейные"] = [
            {"target": "develop:wb.temp:kelvin", "label": "Температура по родной шкале Кельвина"}]
        groups["PhotoCraft"] = [
            {"target": "field:photocraft:ui.set:brushSize:1:2500", "label": "Размер кисти"},
            {"target": "field:photocraft:tools.setBrush:hardness:0:100", "label": "Hardness"},
            {"target": "field:photocraft:tools.setBrush:opacity:0:100", "label": "Opacity"},
            {"target": "field:photocraft:tools.setBrush:flow:0:100", "label": "Flow"},
            {"target": "field:photocraft:ui.set:zoom:0.1:8", "label": "Zoom"},
            {"target": "cmd:edit.undo", "label": "Undo (только в активном приложении)"},
        ]
        groups["Переключение приложений"] = [
            {"target": f"switch:{name}", "label": f"→ {name}"} for name in self.bridge.targets]
        return groups

    def _develop_controls(self) -> list[dict]:
        for name, t in self.bridge.targets.items():
            if t.kind != "develop":
                continue
            try:
                if t.client.sock is None:
                    t.resolve()
                    t.client.connect()
                state = t.client.execute("library.state")
                if not (state or {}).get("selection", {}).get("active"):
                    return []
                return t.client.execute("develop.controls") or []
            except Exception:
                return []
        return []

    # -- mutations ----------------------------------------------------------
    def assign(self, key: str, target: str) -> dict:
        try:
            new = binding_from_target(key, target)
        except ValueError as exc:
            return {"ok": False, "message": str(exc)}
        b = self.bridge
        with self.lock:
            b.bindings = [x for x in b.bindings if binding_key(x) != key]
            b.bindings.append(new)
            b.meta, b.values = b.meta, b.values      # keep runtime state
        return {"ok": True, "message": f"{label_of(key)} → {target}"}

    def unassign(self, key: str) -> dict:
        b = self.bridge
        with self.lock:
            b.bindings = [x for x in b.bindings if binding_key(x) != key]
        return {"ok": True, "message": f"{label_of(key)} освобождён"}

    def save(self) -> dict:
        apps, original = {}, (self.bridge.cfg.get("apps") or {})
        for name, t in self.bridge.targets.items():
            sub = {"host": t.client.host, "port": t.client.port, "kind": t.kind}
            if original.get(name, {}).get("settings_dir"):
                sub["settings_dir"] = original[name]["settings_dir"]
            apps[name] = sub
        text = dump_config(self.bridge.cfg, self.bridge.bindings, apps)
        try:
            with open(self.config_path, "w", encoding="utf-8") as fh:
                fh.write(text)
        except OSError as exc:
            return {"ok": False, "message": f"не записал {self.config_path}: {exc}"}
        return {"ok": True, "message": f"сохранено: {self.config_path} "
                                      f"({len(self.bridge.bindings)} привязок)"}


def make_handler(learner: Learner):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):        # keep the console quiet
            pass

        def _send(self, code: int, body: bytes, ctype: str):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj, code: int = 200):
            self._send(code, json.dumps(obj, ensure_ascii=False).encode(), "application/json")

        def do_GET(self):
            if self.path in ("/", "/index.html"):
                self._send(200, PAGE.encode(), "text/html; charset=utf-8")
            elif self.path == "/api/state":
                self._json(learner.state())
            elif self.path == "/api/catalog":
                self._json(learner.catalog())
            else:
                self._json({"ok": False, "error": "not found"}, 404)

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
            except ValueError:
                body = {}
            if self.path == "/api/assign":
                self._json(learner.assign(body.get("key", ""), body.get("target", "")))
            elif self.path == "/api/unassign":
                self._json(learner.unassign(body.get("key", "")))
            elif self.path == "/api/save":
                self._json(learner.save())
            elif self.path == "/api/simulate" and learner.fake:
                learner.bridge.midi.push(body)
                self._json({"ok": True})
            else:
                self._json({"ok": False, "error": "not found"}, 404)

    return Handler


def serve(bridge, config_path: str, port: int = 8899, fake: bool = False) -> ThreadingHTTPServer:
    learner = Learner(bridge, config_path, fake)
    bridge.on_message = learner.record          # the bridge calls this for every message
    httpd = ThreadingHTTPServer(("127.0.0.1", port), make_handler(learner))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd
