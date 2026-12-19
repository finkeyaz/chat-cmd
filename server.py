"""Serveur du chat CMD (stdlib uniquement)."""
import json
import math
import os
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

PORT = int(os.environ.get("PORT", "10000"))
ADMIN_CODE = os.environ.get("ADMIN_CODE", "1455")
MAX_MIN = 525600

cond = threading.Condition()
users = {}      # id -> {name, color, typing, typing_until, last_seen, admin, cid}
messages = []
bans = []       # {name, cid, until, reason}
mutes = []
state = {"version": 1, "msg_id": 0, "rev": 0}


# ------------------------------------------------------------------ outils
def ok(notice=None):
    r = {"ok": True}
    if notice:
        r["notice"] = notice
    return r


def err(msg):
    return {"ok": False, "error": msg}


def bump():
    """A appeler avec `cond` pris : signale un changement aux clients."""
    state["version"] += 1
    cond.notify_all()


def clean_name(s):
    return "_".join(str(s).split())[:16]


def fmt_min(n):
    if n < 60:
        return f"{n} min"
    h, m = divmod(n, 60)
    return f"{h} h" if m == 0 else f"{h} h {m} min"


def parse_minutes(s):
    try:
        n = int(s)
    except (TypeError, ValueError):
        return None
    return n if 1 <= n <= MAX_MIN else None


def restricted(lst, name_l, cid):
    now = time.time()
    for e in lst:
        if e["until"] > now and (e["name"] == name_l or (cid and e["cid"] == cid)):
            return e
    return None


def remaining(e):
    return max(1, int(math.ceil(e["until"] - time.time())))


def mute_text(e):
    return (f"Tu es mute (encore {fmt_min(max(1, math.ceil(remaining(e) / 60)))})"
            f" — raison : {e['reason']}")


def find_user(name, exact):
    nl = name.lower()
    for uid, u in users.items():
        if u["name"].lower() == nl:
            return uid, u
    if not exact:
        c = [(k, v) for k, v in users.items() if v["name"].lower().startswith(nl)]
        if len(c) == 1:
            return c[0]
    return None, None


def add_message(name, color, text, system=False, owner=None, to=None,
                to_name=None, adm=False, ann=False):
    state["msg_id"] += 1
    state["rev"] += 1
    m = {"id": state["msg_id"], "rev": state["rev"], "name": name, "color": color,
         "text": text, "system": system, "ts": time.time(), "owner": owner,
         "to": to, "to_name": to_name, "adm": adm, "ann": ann,
         "edited": False, "deleted": False}
    messages.append(m)
    del messages[:-300]
    return m


def get_msg(mid):
    for m in reversed(messages):
        if m["id"] == mid:
            return m
    return None


def visible(m, uid):
    return m["to"] is None or m["owner"] == uid or m["to"] == uid


def view(m, uid):
    v = {k: m[k] for k in ("id", "name", "color", "text", "system", "ts",
                           "adm", "ann", "edited", "deleted")}
    v["mine"] = m["owner"] is not None and m["owner"] == uid
    if m["to"] is not None:
        v["pm"] = "out" if m["owner"] == uid else "in"
        v["peer"] = m["to_name"] if m["owner"] == uid else m["name"]
    return v


def snapshot(since, uid):
    return {
        "ok": True,
        "v": state["version"],
        "last": state["rev"],
        "messages": [view(m, uid) for m in messages
                     if m["rev"] > since and visible(m, uid)],
        "users": [{"name": u["name"], "color": u["color"], "typing": u["typing"],
                   "adm": u["admin"]} for u in users.values()],
    }


# ------------------------------------------------------------------ ban / mute
def do_restrict(kind, name, minutes, reason, kick=False):
    lst = bans if kind == "ban" else mutes
    _, t = find_user(name, exact=True)
    if t and t["admin"]:
        return err("Impossible : cette personne est admin.")
    shown = t["name"] if t else name
    cid = t["cid"] if t else None
    if cid and any(x["admin"] and x["cid"] == cid for x in users.values()):
        cid = None   # même PC qu'un admin : on ne bloque que le nom
    nl = shown.lower()
    lst[:] = [e for e in lst if e["name"] != nl]
    lst.append({"name": nl, "cid": cid, "until": time.time() + minutes * 60,
                "reason": reason})
    if kind == "ban":
        for k, x in list(users.items()):
            if not x["admin"] and (x["name"].lower() == nl or (cid and x["cid"] == cid)):
                del users[k]
        if kick:
            add_message("", 0, f"{shown} a été expulsé", True)
        else:
            add_message("", 0, f"{shown} a été banni ({fmt_min(minutes)}) — raison : {reason}", True)
    else:
        add_message("", 0, f"{shown} est mute ({fmt_min(minutes)}) — raison : {reason}", True)
    bump()
    if t:
        return ok()
    return ok(f"Personne de connecté sous le nom « {name} », mais le nom est quand même "
              + ("banni." if kind == "ban" else "mute."))


def do_unrestrict(kind, name):
    lst = bans if kind == "ban" else mutes
    nl = name.lower()
    before = len(lst)
    lst[:] = [e for e in lst if e["name"] != nl]
    if len(lst) == before:
        return err("Personne de " + ("banni" if kind == "ban" else "mute") + " sous ce nom.")
    add_message("", 0, f"{name} a été débanni" if kind == "ban"
                else f"{name} peut de nouveau écrire", True)
    bump()
    return ok()


# ------------------------------------------------------------------ commandes
def run_command(uid, u, text):
    parts = text.strip().split(None, 1)
    cmd = parts[0].lower()
    rest = parts[1] if len(parts) > 1 else ""

    if cmd == "/admin":
        if u["admin"]:
            return ok("Tu es déjà admin.")
        if rest.strip() != ADMIN_CODE:
            return err("Code incorrect.")
        u["admin"] = True
        add_message("", 0, f"{u['name']} est maintenant admin", True)
        bump()
        return ok("Tu es admin. Tape /help pour voir les commandes.")

    if cmd == "/mp":
        sp = rest.split(None, 1)
        if len(sp) < 2:
            return err("Usage : /mp [nom] [message]")
        e = restricted(mutes, u["name"].lower(), u["cid"])
        if e:
            return err(mute_text(e))
        tid, t = find_user(sp[0], exact=False)
        if not t:
            return err(f"Personne ne s'appelle « {sp[0]} » en ligne.")
        if tid == uid:
            return err("Tu ne peux pas t'écrire à toi-même.")
        body = sp[1].strip()[:500]
        if not body:
            return err("Message vide.")
        u["typing"] = False
        add_message(u["name"], u["color"], body, owner=uid, to=tid,
                    to_name=t["name"], adm=u["admin"])
        bump()
        return ok()

    if cmd in ("/ban", "/unban", "/mute", "/unmute", "/kick", "/clear", "/annonce"):
        if not u["admin"]:
            return err("Réservé aux admins.")
        if cmd in ("/ban", "/mute"):
            sp = rest.split(None, 2)
            n = parse_minutes(sp[1]) if len(sp) > 1 else None
            if n is None:
                return err(f"Usage : {cmd} [nom] [minutes] [raison]")
            reason = sp[2].strip()[:200] if len(sp) > 2 else "Aucune raison"
            return do_restrict(cmd[1:], sp[0], n, reason)
        if cmd == "/kick":
            if not rest.strip():
                return err("Usage : /kick [nom]")
            return do_restrict("ban", rest.split()[0], 1, "Expulsé par un admin", kick=True)
        if cmd in ("/unban", "/unmute"):
            if not rest.strip():
                return err(f"Usage : {cmd} [nom]")
            return do_unrestrict(cmd[3:], rest.split()[0])
        if cmd == "/clear":
            for m in messages:
                if not m["deleted"]:
                    m["deleted"] = True
                    state["rev"] += 1
                    m["rev"] = state["rev"]
            add_message("", 0, f"Chat effacé par {u['name']}", True)
            bump()
            return ok()
        if cmd == "/annonce":
            if not rest.strip():
                return err("Usage : /annonce [texte]")
            add_message("", 0, rest.strip()[:300], True, ann=True)
            bump()
            return ok()

    return err("Commande inconnue. Tape /help.")


def authed(path, uid, d):
    u = users.get(uid)
    if not u:
        return err("unknown")
    u["last_seen"] = time.time()

    if path == "/send":
        e = restricted(mutes, u["name"].lower(), u["cid"])
        if e:
            return err(mute_text(e))
        text = str(d.get("text", "")).strip()[:500]
        if text:
            u["typing"] = False
            add_message(u["name"], u["color"], text, owner=uid, adm=u["admin"])
            bump()
        return ok()

    if path == "/typing":
        on = bool(d.get("on", True))
        if on:
            u["typing_until"] = time.time() + 3
        if u["typing"] != on:
            u["typing"] = on
            bump()
        return ok()

    if path == "/edit":
        try:
            m = get_msg(int(d.get("mid", 0)))
        except (TypeError, ValueError):
            m = None
        if not m or m["system"] or m["deleted"] or m["owner"] != uid:
            return err("Impossible de modifier ce message.")
        text = str(d.get("text", "")).strip()[:500]
        if not text:
            return err("Message vide.")
        if text != m["text"]:
            m["text"] = text
            m["edited"] = True
            state["rev"] += 1
            m["rev"] = state["rev"]
            bump()
        return ok()

    if path == "/delete":
        try:
            m = get_msg(int(d.get("mid", 0)))
        except (TypeError, ValueError):
            m = None
        if not m or m["system"] or m["deleted"]:
            return err("Message introuvable.")
        if m["owner"] != uid and (not u["admin"] or m["to"] is not None):
            return err("Tu ne peux pas supprimer ce message.")
        m["deleted"] = True
        state["rev"] += 1
        m["rev"] = state["rev"]
        if m["to"] is None:
            if m["owner"] == uid:
                add_message("", 0, f"{u['name']} a supprimé un message", True)
            else:
                add_message("", 0, f"{u['name']} (admin) a supprimé un message de {m['name']}", True)
        bump()
        return ok()

    if path == "/cmd":
        return run_command(uid, u, str(d.get("text", "")))

    if path == "/leave":
        del users[uid]
        add_message("", 0, f"{u['name']} a quitté le chat", True)
        bump()
        return ok()

    return err("not found")


def join(d):
    raw = clean_name(d.get("name", "")) or "Anonyme"
    cid = str(d.get("cid", "") or "")[:64] or None
    try:
        color = max(0, min(255, int(d.get("color", 15))))
    except (TypeError, ValueError):
        color = 15
    with cond:
        e = restricted(bans, raw.lower(), cid)
        if e:
            return {"ok": False, "error": "banned", "reason": e["reason"],
                    "remaining": remaining(e)}
        taken = {u["name"].lower() for u in users.values()}
        name, i = raw, 2
        while name.lower() in taken:
            name = f"{raw[:13]}{i}"
            i += 1
        uid = uuid.uuid4().hex
        users[uid] = {"name": name, "color": color, "typing": False, "typing_until": 0,
                      "last_seen": time.time(), "admin": False, "cid": cid}
        add_message("", 0, f"{name} a rejoint le chat", True)
        bump()
        return {"ok": True, "id": uid, "name": name, "last": state["rev"]}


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
            bans[:] = [e for e in bans if e["until"] > now]
            mutes[:] = [e for e in mutes if e["until"] > now]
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
                return self.send_json(err("bad request"))
            data = None
            with cond:
                if uid in users:
                    users[uid]["last_seen"] = time.time()
                    cond.wait_for(
                        lambda: state["version"] != v or uid not in users, timeout=12)
                    if uid in users:
                        users[uid]["last_seen"] = time.time()
                        data = snapshot(since, uid)
            return self.send_json(data or err("unknown"))
        self.send_json(err("not found"))

    def do_POST(self):
        try:
            n = int(self.headers.get("Content-Length", "0"))
            d = json.loads(self.rfile.read(n).decode() or "{}")
            if not isinstance(d, dict):
                raise ValueError
        except Exception:
            return self.send_json(err("bad json"))
        path = urlparse(self.path).path
        if path == "/join":
            return self.send_json(join(d))
        with cond:
            res = authed(path, str(d.get("id", "")), d)
        self.send_json(res)


if __name__ == "__main__":
    threading.Thread(target=reaper, daemon=True).start()
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    srv.daemon_threads = True
    print(f"Serveur chat lancé sur le port {PORT}")
    srv.serve_forever()
