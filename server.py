"""Serveur du chat CMD - aucune dépendance (stdlib uniquement)."""
import json
import os
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

PORT = int(os.environ.get("PORT", "10000"))

cond = threading.Condition()
users = {}      # id -> {name, color, typing, typing_until, last_seen}
messages = []   # derniers messages
state = {"version": 1, "msg_id": 0}


def bump():
    """A appeler avec `cond` pris : signale un changement aux clients."""
    state["version"] += 1
    cond.notify_all()


def add_message(name, color, text, system=False):
    state["msg_id"] += 1
    messages.append({
        "id": state["msg_id"], "name": name, "color": color,
        "text": text, "system": system, "ts": time.time(),
    })
    del messages[:-200]


def snapshot(since):
    return {
        "ok": True,
        "v": state["version"],
        "last": state["msg_id"],
        "messages": [m for m in messages if m["id"] > since],
        "users": [{"name": u["name"], "color": u["color"], "typing": u["typing"]}
                  for u in users.values()],
    }


def reaper():
    while True:
        time.sleep(1)
        now = time.time()
        with cond:
            changed = False
            for uid, u in list(users.items()):
                if now - u["last_seen"] > 45:
                    del users[uid]
                    add_message("", 0, f"{u['name']} a quitté le chat", True)
                    changed = True
                elif u["typing"] and now > u["typing_until"]:
                    u["typing"] = False
                    changed = True
            if changed:
                bump()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send_json(self, obj):
        body = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_HEAD(self):
        self.send_response(200)
        self.end_headers()

    def do_GET(self):
        url = urlparse(self.path)
        q = parse_qs(url.query)
        if url.path in ("/", "/ping"):
            return self.send_json({"ok": True, "users": len(users)})
        if url.path == "/poll":
            uid = q.get("id", [""])[0]
            try:
                v = int(q.get("v", ["0"])[0])
                since = int(q.get("since", ["0"])[0])
            except ValueError:
                return self.send_json({"ok": False, "error": "bad request"})
            data = None
            with cond:
                if uid in users:
                    users[uid]["last_seen"] = time.time()
                    cond.wait_for(
                        lambda: state["version"] != v or uid not in users, timeout=12)
                    if uid in users:
                        users[uid]["last_seen"] = time.time()
                        data = snapshot(since)
            return self.send_json(data or {"ok": False, "error": "unknown"})
        self.send_json({"ok": False, "error": "not found"})

    def do_POST(self):
        try:
            n = int(self.headers.get("Content-Length", "0"))
            d = json.loads(self.rfile.read(n).decode() or "{}")
        except Exception:
            return self.send_json({"ok": False, "error": "bad json"})
        path = urlparse(self.path).path

        if path == "/join":
            name = str(d.get("name", "")).strip()[:16] or "Anonyme"
            try:
                color = max(0, min(255, int(d.get("color", 15))))
            except (TypeError, ValueError):
                color = 15
            with cond:
                taken = {u["name"].lower() for u in users.values()}
                base, i = name, 2
                while name.lower() in taken:
                    name = f"{base[:13]}{i}"
                    i += 1
                uid = uuid.uuid4().hex
                users[uid] = {"name": name, "color": color, "typing": False,
                              "typing_until": 0, "last_seen": time.time()}
                add_message("", 0, f"{name} a rejoint le chat", True)
                bump()
                res = {"ok": True, "id": uid, "name": name, "last": state["msg_id"]}
            return self.send_json(res)

        uid = str(d.get("id", ""))
        with cond:
            u = users.get(uid)
            if not u:
                return self.send_json({"ok": False, "error": "unknown"})
            u["last_seen"] = time.time()
            if path == "/send":
                text = str(d.get("text", "")).strip()[:500]
                if text:
                    u["typing"] = False
                    add_message(u["name"], u["color"], text)
                    bump()
            elif path == "/typing":
                u["typing_until"] = time.time() + 3
                if not u["typing"]:
                    u["typing"] = True
                    bump()
            elif path == "/leave":
                del users[uid]
                add_message("", 0, f"{u['name']} a quitté le chat", True)
                bump()
            else:
                return self.send_json({"ok": False, "error": "not found"})
        self.send_json({"ok": True})


if __name__ == "__main__":
    threading.Thread(target=reaper, daemon=True).start()
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    srv.daemon_threads = True
    print(f"Serveur chat lancé sur le port {PORT}")
    srv.serve_forever()
