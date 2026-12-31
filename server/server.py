"""KeyPresser server - see and control KeyPresser on your PCs.

Run:   pip install flask waitress
       set KP_ADMIN_PASSWORD=your-password      (Linux: export ...)
       python server.py --port 5055

Add a PC (prints its token, paste it in KeyPresser -> ☁ Connect):
       python server.py --add-pc "PC-1"

Data is kept in the folder  data/  next to this file (JSON files).
"""
import argparse
import hmac
import shutil
import json
import urllib.parse
import re
import os
import secrets
import threading
import time
from functools import wraps

from flask import (Flask, Response, abort, jsonify, redirect, render_template_string,
                   request, send_file, session, url_for)

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get("KP_DATA", os.path.join(HERE, "data"))
os.makedirs(DATA, exist_ok=True)
PCS_FILE = os.path.join(DATA, "pcs.json")
SECRET_FILE = os.path.join(DATA, "secret.key")

SERVER_CODE = ""      # set by the build: fingerprint of this server.py
SERVER_BUILD = 0
UPDATE_BASE = os.environ.get(
    "KP_UPDATE_URL",
    "https://github.com/3dworldfreenow/macro-recorder/releases/download/"
    "keypresser")

HB_SLOW = 15          # seconds between heartbeats normally
LIVE_SECS = 15        # pictures stop 15 s after nobody is watching
ONLINE_SECS = 45      # no heartbeat for this long = offline
APP_CMDS = {"start", "stop", "pause", "resume", "restart_project",
            "open_project", "restart_app", "skip_step", "goto_step",
            "next_loop", "set_var", "shot", "get_terms", "update_app",
            "check_update", "get_file", "put_file", "steppics", "run_step", "start_later", "cancel_later", "airplane", "wake",
            "cam_start", "cam_stop"}
KEY_CMDS = {"key", "type", "click", "scroll", "swipe"}          # need "allow remote keyboard"

app = Flask(__name__)
if not os.path.exists(SECRET_FILE):
    with open(SECRET_FILE, "w") as f:
        f.write(secrets.token_hex(32))
app.secret_key = open(SECRET_FILE).read().strip()

LOCK = threading.Lock()
PCS = {}          # token -> {"name": ...}
STATE = {}        # name -> live info (memory)


def load_pcs():
    global PCS
    try:
        with open(PCS_FILE, encoding="utf-8") as f:
            PCS = json.load(f)
    except (OSError, ValueError):
        PCS = {}


def save_pcs():
    tmp = PCS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(PCS, f, indent=2)
    os.replace(tmp, PCS_FILE)


def pc_state(name):
    st = STATE.get(name)
    if st is None:
        st = STATE[name] = {"status": {}, "last_seen": 0, "queue": [],
                            "cond": threading.Condition(LOCK), "log": [],
                            "live_until": 0, "shot": None, "shot_time": 0,
                            "next_id": 1, "acks": {}, "ip": ""}
    return st


def add_log(st, text):
    st["log"].append(f"{time.strftime('%H:%M:%S')}  {text}")
    del st["log"][:-200]


GUESTS_FILE = os.path.join(DATA, "guests.json")
GUESTS = {}          # sha256(link token) -> {"pc", "exp", "created", "label"}


def load_guests():
    try:
        with open(GUESTS_FILE, encoding="utf-8") as f:
            GUESTS.update(json.load(f))
    except (OSError, ValueError):
        pass


def save_guests():
    now = time.time()
    for k in [k for k, g in GUESTS.items() if g["exp"] < now - 60]:
        del GUESTS[k]                             # ended links go away
    tmp = GUESTS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(GUESTS, f, indent=1)
    os.replace(tmp, GUESTS_FILE)


def _ghash(tok):
    import hashlib
    return hashlib.sha256(("guest:" + tok).encode()).hexdigest()


load_pcs()
load_guests()


# ------------------------------------------------------------ PC side API
SRV_SET_FILE = os.path.join(DATA, "server_settings.json")
SRV_SET = {"strict": False}
NONCES = {}          # pc id -> {nonce: time}  (stops replays)


def load_srv_set():
    try:
        with open(SRV_SET_FILE, encoding="utf-8") as f:
            SRV_SET.update(json.load(f))
    except Exception:
        pass


def save_srv_set():
    tmp = SRV_SET_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(SRV_SET, f, indent=1)
    os.replace(tmp, SRV_SET_FILE)


def _pid(tok):
    import hashlib
    return hashlib.sha256(tok.encode()).hexdigest()[:16]


def _check_signed():
    """🔐 The app signs every request with its token (HMAC-SHA256 over
    method, path, time, a random nonce and the body). The token itself is
    never sent. Returns (name, error)."""
    import hashlib
    h = request.headers
    pid, ts, nonce, sig = (h.get("X-KP-Id", ""), h.get("X-KP-Time", ""),
                           h.get("X-KP-Nonce", ""), h.get("X-KP-Sig", ""))
    tok = name = None
    for t, info in PCS.items():
        if hmac.compare_digest(_pid(t), pid):
            tok, name = t, info["name"]
    if not tok:
        return None, "bad token"
    try:
        ts_i = int(ts)
    except ValueError:
        return None, "bad time"
    now = time.time()
    if abs(now - ts_i) > 300:
        return None, "clock"
    path = request.path + ("?" + request.query_string.decode()
                           if request.query_string else "")
    msg = "\n".join([request.method.upper(), path, ts, nonce,
                     hashlib.sha256(request.get_data()).hexdigest()])
    good = hmac.new(tok.encode(), msg.encode(), hashlib.sha256).hexdigest()
    if not (len(nonce) >= 8 and hmac.compare_digest(good, sig)):
        return None, "bad signature"
    seen = NONCES.setdefault(pid, {})
    if nonce in seen:
        return None, "replay"
    seen[nonce] = now
    if len(seen) > 2000:
        for k in [k for k, v in seen.items() if v < now - 600]:
            del seen[k]
    return name, None


load_srv_set()


def pc_auth(fn):
    @wraps(fn)
    def inner(*a, **kw):
        if request.headers.get("X-KP-Sig"):
            with LOCK:
                name, err = _check_signed()
            if err == "clock":
                return jsonify(error="clock", time=time.time()), 401
            if not name:
                return jsonify(error=err), 401
            how = "signed"
        else:
            if SRV_SET.get("strict"):
                return jsonify(error="only signed KeyPresser apps can "
                               "connect - update KeyPresser"), 401
            tok = request.headers.get("Authorization", "")
            tok = tok[7:] if tok.startswith("Bearer ") else ""
            name = None
            for t, info in PCS.items():
                if tok and hmac.compare_digest(t, tok):
                    name = info["name"]
            if not name:
                return jsonify(error="bad token"), 401
            how = "token"
        with LOCK:
            pc_state(name)["auth"] = how
        return fn(name, *a, **kw)
    return inner


def _take_cmds(st):
    cmds, st["queue"] = st["queue"], []
    return cmds


def _reply(st):
    pics = st["live_until"] > time.time()
    live = pics or st.get("quick_until", 0) > time.time()
    return {"cmds": _take_cmds(st), "live": live, "pics": pics,
            "time": time.time(),
            "every": 1.5 if live else HB_SLOW,
            "shot_every": st["status"].get("_shot_every", 2) if live else 0}


@app.post("/api/hb")
@pc_auth
def api_hb(name):
    data = request.get_json(silent=True) or {}
    with LOCK:
        st = pc_state(name)
        was = st["last_seen"]
        st["status"] = data
        st["last_seen"] = time.time()
        st["ip"] = request.remote_addr or ""
        if data.get("android"):          # remember it is a phone (📷 Camera)
            t_ = pc_by_name(name)
            if not PCS[t_].get("phone"):
                PCS[t_]["phone"] = True
                save_pcs()
        if time.time() - was > ONLINE_SECS:
            add_log(st, f"🟢 online (KeyPresser {data.get('version', '?')})")
        return jsonify(_reply(st))


@app.get("/api/wait")
@pc_auth
def api_wait(name):
    """Long-poll: answers as soon as a command is waiting (live mode)."""
    timeout = min(30.0, float(request.args.get("t", 25)))
    end = time.time() + timeout
    with LOCK:
        st = pc_state(name)
        st["last_seen"] = time.time()
        while not st["queue"] and time.time() < end \
                and max(st["live_until"], st.get("quick_until", 0)) \
                > time.time():
            st["cond"].wait(min(1.0, end - time.time()))
        st["last_seen"] = time.time()
        return jsonify(_reply(st))


@app.post("/api/shot")
@pc_auth
def api_shot(name):
    img = request.get_data()
    if not img or len(img) > 3_000_000:
        return jsonify(error="bad image"), 400
    cap = float(request.headers.get("X-Captured", 0) or 0)
    with LOCK:
        st = pc_state(name)
        if cap and cap <= st.get("shot_cap", 0):
            return jsonify(ok=True, old=True)   # an older picture: skip it
        now = time.time()
        st["shot"], st["shot_time"], st["shot_cap"] = img, now, cap
        st["shot_size"] = request.headers.get("X-Screen", "")
        fr = st.setdefault("frames", [])
        fr.append(now)
        del fr[:-120]
        _count_bytes(st, len(img))
        # a normal picture is also a full picture for 🧩 smart viewers
        # (guest links work whatever speed you picked)
        sm = st.setdefault("smart", {"frames": [], "need_key": True,
                                     "sid": 0})
        sm["sid"] += 1
        sm["frames"] = [{"sid": sm["sid"], "kind": "key", "tiles": [],
                         "tile": 64, "per": 16, "size": "", "data": img}]
        st["cond"].notify_all()                 # wake waiting dashboards
    return jsonify(ok=True)


def _count_bytes(st, n):
    b = st.setdefault("bytes", [])
    b.append((time.time(), n))
    del b[:-400]


@app.post("/api/hd")
@pc_auth
def api_hd(name):
    """📸 One full-size, sharp picture (asked with 📸 HD)."""
    data = request.get_data()
    if not data or len(data) > 15_000_000:
        return jsonify(error="bad image"), 400
    with LOCK:
        st = pc_state(name)
        st["hd"], st["hd_time"] = data, time.time()
        st["hd_size"] = request.args.get("size", "")
    return jsonify(ok=True)


@app.post("/api/runresult")
@pc_auth
def api_runresult(name):
    """📋 What a ▶ Run (from the server) did, read and set."""
    d = request.get_json(silent=True)
    if not isinstance(d, dict) or len(request.get_data()) > 6_000_000:
        return jsonify(error="bad report"), 400
    d["time"] = time.time()
    with LOCK:
        pc_state(name)["runres"] = d
    return jsonify(ok=True)


@app.post("/api/steppic")
@pc_auth
def api_steppic(name):
    """📷 A small picture after a step (or when a step failed)."""
    data = request.get_data()
    if not data or len(data) > 3_000_000:
        return jsonify(error="bad image"), 400
    with LOCK:
        st = pc_state(name)
        sp = st.setdefault("steppics", [])
        st["steppic_id"] = st.get("steppic_id", 0) + 1
        sp.append({"id": st["steppic_id"], "t": time.time(),
                   "label": request.args.get("label", "")[:200],
                   "ok": request.args.get("ok", "1") == "1",
                   "project": request.args.get("project", "")[:80],
                   "data": data})
        del sp[:-150]                          # keep the newest 150
    return jsonify(ok=True)


@app.post("/api/smart")
@pc_auth
def api_smart(name):
    """🧩 Smart live: a full picture ('key') or only the squares that
    changed ('delta', all packed in one small JPEG)."""
    data = request.get_data()
    if not data or len(data) > 4_000_000:
        return jsonify(error="bad image"), 400
    h = request.headers
    kind = "key" if h.get("X-Kind") == "key" else "delta"
    try:
        tiles = [[int(a) for a in t.split(",")]
                 for t in (h.get("X-Tiles") or "").split(";") if t]
        tile, per = int(h.get("X-Tile", 64)), int(h.get("X-Per", 16))
    except ValueError:
        return jsonify(error="bad tiles"), 400
    now = time.time()
    with LOCK:
        st = pc_state(name)
        sm = st.setdefault("smart", {"frames": [], "need_key": True,
                                     "sid": 0})
        sm["sid"] += 1
        fr = {"sid": sm["sid"], "kind": kind, "tiles": tiles, "tile": tile,
              "per": per, "size": h.get("X-Size", ""), "data": data}
        if kind == "key":
            sm["frames"], sm["need_key"] = [fr], False
            st["shot"], st["shot_time"] = data, now      # thumbnail too
            st["shot_size"] = h.get("X-Screen", "")
        elif sm["frames"]:
            sm["frames"].append(fr)
            if len(sm["frames"]) > 300:   # long chain: ask for a fresh key
                sm["need_key"] = True
        else:
            sm["need_key"] = True
        st.setdefault("frames", []).append(now)
        del st["frames"][:-120]
        _count_bytes(st, len(data))
        st["cond"].notify_all()
        return jsonify(ok=True, need_key=sm["need_key"])


@app.post("/api/file")
@pc_auth
def api_file(name):
    """A PC sends a settings / project file (asked by get_file)."""
    d = request.get_json(silent=True) or {}
    path, text = str(d.get("path", "")), d.get("text")
    if not isinstance(text, str) or len(text) > 5_000_000:
        return jsonify(error="bad file"), 400
    with LOCK:
        st = pc_state(name)
        st.setdefault("files", {})[path] = {
            "text": text, "time": time.time(), "mtime": d.get("mtime", 0)}
    return jsonify(ok=True)


@app.post("/api/ack")
@pc_auth
def api_ack(name):
    d = request.get_json(silent=True) or {}
    with LOCK:
        st = pc_state(name)
        st["acks"][str(d.get("id"))] = d
        add_log(st, f"{'✔' if d.get('ok') else '✖'} {d.get('cmd', '')} "
                    f"{d.get('msg', '')}".strip())
    return jsonify(ok=True)


# ------------------------------------------------------------ dashboard
def admin_password():
    return os.environ.get("KP_ADMIN_PASSWORD", "")


def login_required(fn):
    @wraps(fn)
    def inner(*a, **kw):
        if os.environ.get("KP_NO_LOGIN") == "1" or session.get("ok"):
            return fn(*a, **kw)
        if request.path.startswith("/ui/"):
            return jsonify(error="login"), 401
        return redirect(url_for("login", next=request.path))
    return inner


def pc_by_name(name):
    for t, info in PCS.items():
        if info["name"] == name:
            return t
    abort(404)


def summary(name):
    st = pc_state(name)
    s = st["status"]
    age = time.time() - st["last_seen"] if st["last_seen"] else None
    online = age is not None and age < ONLINE_SECS
    state = "offline"
    if online:
        state = s.get("state", "stopped")
    return {"name": name, "online": online, "age": age, "state": state,
            "live": st["live_until"] > time.time(),
            "project": s.get("project", ""), "sequence": s.get("sequence", ""),
            "step": s.get("step", ""), "loop": s.get("loop", ""),
            "status": s.get("status", ""), "error": s.get("error", ""),
            "read": s.get("read", ""), "vars": s.get("vars", {}),
            "ai": s.get("ai"), "sched": s.get("sched"),
            "counts": s.get("counts", {}), "projects": s.get("projects", []),
            "keys_allowed": bool(s.get("keys_allowed")),
            "version": s.get("version", ""), "pc": s.get("pc", ""),
            "android": bool(s.get("android")),
            "shot_time": st["shot_time"], "log": st["log"][-60:],
            "started": s.get("started", 0),
            "stream": s.get("stream", {}),
            "steppics": s.get("steppics", ""),
            "fps": round(len([t for t in st.get("frames", [])
                              if t > time.time() - 2]) / 2.0, 1),
            "kbs": round(sum(n for t, n in st.get("bytes", [])
                             if t > time.time() - 3) / 3072.0, 1),
            "ip": st["ip"], "auth": st.get("auth", ""),
            "shot_cfg": st.get("shot_cfg"),
            "guests": sum(1 for g in GUESTS.values()
                          if g["pc"] == name and g["exp"] > time.time())}


@app.route("/login", methods=["GET", "POST"])
def login():
    err = ""
    if request.method == "POST":
        pw = request.form.get("password", "")
        if admin_password() and hmac.compare_digest(pw, admin_password()):
            session["ok"] = True
            session.permanent = True
            return redirect(request.args.get("next") or "/")
        err = "Wrong password" if admin_password() else \
            "Set KP_ADMIN_PASSWORD on the server first"
    return render_template_string(LOGIN_HTML, err=err)


@app.get("/logout")
def logout():
    session.clear()
    return redirect("/login")


@app.get("/")
@login_required
def home():
    return render_template_string(HOME_HTML)


@app.get("/ui/pc/<name>/file")
@login_required
def ui_file(name):
    pc_by_name(name)
    with LOCK:
        f = pc_state(name).get("files", {}).get(request.args.get("path", ""))
        return jsonify(f or {})


LIB_DIR = os.path.join(DATA, "library")
PATH_RE = re.compile(r"^(keypresser_settings\.json|projects/[^/\\:*?\"<>|]{1,80}"
                     r"\.json)$")


def lib_path(name):
    """A file in the server's library (data/library/<name>.json)."""
    n = str(name or "").strip()
    if not n.lower().endswith(".json"):
        n += ".json"
    if not re.match(r"^[^/\\:*?\"<>|]{1,90}\.json$", n, re.I) or \
            n.startswith(".") or ".." in n:
        abort(400, "bad file name")
    return os.path.join(LIB_DIR, n), n


def check_json(text):
    if not isinstance(text, str) or len(text) > 5_000_000:
        abort(400, "the file is missing or too big")
    try:
        v = json.loads(text)
    except ValueError as e:
        abort(400, f"not valid JSON: {e}")
    if not isinstance(v, dict):
        abort(400, "the file must be a JSON object { … }")
    return v


@app.errorhandler(400)
def bad_request(e):
    return jsonify(error=getattr(e, "description", "bad request")), 400


@app.get("/library")
@login_required
def library_page():
    return render_template_string(FILES_HTML, name="")


@app.get("/ui/library")
@login_required
def ui_library():
    os.makedirs(LIB_DIR, exist_ok=True)
    out = []
    for n in sorted(os.listdir(LIB_DIR), key=str.lower):
        f = os.path.join(LIB_DIR, n)
        if n.lower().endswith(".json") and os.path.isfile(f):
            out.append({"name": n, "size": os.path.getsize(f),
                        "time": os.path.getmtime(f)})
    r = jsonify(out)
    r.headers["Cache-Control"] = "no-store"
    return r


@app.route("/ui/library/file", methods=["GET", "POST", "DELETE"])
@login_required
def ui_library_file():
    if request.method == "POST":
        d = request.get_json(silent=True) or {}
        path, n = lib_path(d.get("name"))
        check_json(d.get("text"))
        os.makedirs(LIB_DIR, exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(d["text"])
        os.replace(tmp, path)
        return jsonify(ok=True, name=n)
    path, n = lib_path(request.args.get("name"))
    if not os.path.isfile(path):
        return jsonify(error="not in the library"), 404
    if request.method == "DELETE":
        os.remove(path)
        return jsonify(ok=True)
    with open(path, encoding="utf-8") as f:
        r = jsonify(name=n, text=f.read(), time=os.path.getmtime(path))
    r.headers["Cache-Control"] = "no-store"
    return r


@app.post("/ui/send")
@login_required
def ui_send():
    """Send one file to many PCs (each gets its own put_file command)."""
    d = request.get_json(silent=True) or {}
    path, text = str(d.get("path", "")), d.get("text")
    if not PATH_RE.match(path):
        abort(400, "the PC file must be keypresser_settings.json or "
                   "projects/<name>.json")
    v = check_json(text)
    if path.startswith("projects/") and not isinstance(v.get("seqs"), list):
        abort(400, "this is not a KeyPresser project (no \"seqs\" list) - "
                   "send it as settings instead?")
    names = [str(n) for n in (d.get("pcs") or [])]
    for n in names:
        pc_by_name(n)
    ids = {}
    with LOCK:
        for n in names:
            st = pc_state(n)
            cid = st["next_id"]
            st["next_id"] += 1
            st["queue"].append({"id": cid, "cmd": "put_file", "path": path,
                                "text": text, "force": bool(d.get("force"))})
            st["quick_until"] = time.time() + 60          # deliver it fast
            add_log(st, f"→ put_file {path} (sent from the editor)")
            st["cond"].notify_all()
            ids[n] = cid
    return jsonify(ok=True, ids=ids)


@app.get("/pc/<name>/files")
@login_required
def files_page(name):
    pc_by_name(name)
    return render_template_string(FILES_HTML, name=name)


_SRV_INFO = {"t": 0, "info": None, "err": ""}


# ------------------------------------------------------------ ⬆ update hub
# The server keeps the newest PC app and phone app and hands them only to
# its own signed PCs / phones. It reads them from GitHub - with a token
# (⬆ Updates page) when the repos are private.
GH_TOKEN_FILE = os.path.join(DATA, "github_token")
UPD_DIR = os.path.join(DATA, "updates")
UPD_SRC = {
    "pc": {"repo": "3dworldfreenow/macro-recorder", "tag": "keypresser",
           "files": ["KeyPresser.zip", "KeyPresser.exe"],
           "name": "💻 PC app"},
    "phone": {"repo": "3dworldfreenow/syn_key_app", "tag": "latest",
              "files": ["KeyPresser.apk"], "name": "📱 Phone app"},
}
UPD = {"busy": {}, "err": {}, "gh": {}, "t": {}, "prog": {}}


def gh_token():
    t = os.environ.get("KP_GITHUB_TOKEN", "").strip()
    if t:
        return t
    try:
        with open(GH_TOKEN_FILE) as f:
            return f.read().strip()
    except OSError:
        return ""


def _gh_req(url, accept="application/vnd.github+json"):
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": "KeyPresser",
                                               "Accept": accept})
    tok = gh_token()
    if tok:      # not sent on to the download host GitHub redirects to
        req.add_unredirected_header("Authorization", "Bearer " + tok)
    return req


def gh_assets(repo, tag):
    """{file name: asset id} of a GitHub release (token if set)."""
    import urllib.request
    import urllib.error
    try:
        with urllib.request.urlopen(_gh_req(
                f"https://api.github.com/repos/{repo}/releases/tags/{tag}"),
                timeout=30) as r:
            d = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code in (401, 403, 404):
            raise RuntimeError(
                f"GitHub says {e.code} for {repo} - "
                + ("check the token on the ⬆ Updates page" if gh_token()
                   else "if the repo is private, add a token on the "
                        "⬆ Updates page"))
        raise
    return {a["name"]: a["id"] for a in d.get("assets", [])}


def gh_download(repo, aid, path=None, timeout=600, progress=None):
    """Download a release file (to path, or return the bytes)."""
    import urllib.request
    with urllib.request.urlopen(_gh_req(
            f"https://api.github.com/repos/{repo}/releases/assets/{aid}",
            "application/octet-stream"), timeout=timeout) as r:
        if path is None:
            return r.read()
        total = int(r.headers.get("Content-Length") or 0)
        got = 0
        with open(path, "wb") as f:
            while True:
                b = r.read(256 * 1024)
                if not b:
                    break
                f.write(b)
                got += len(b)
                if progress and total:
                    progress(got / total)
    return path


def _get_url(url, timeout=30):
    """A file from a GitHub release - through the API with the token when
    one is set (private repos), else straight."""
    import urllib.request
    m = re.match(r"^https://github\.com/([^/]+/[^/]+)/releases/download/"
                 r"([^/]+)/(.+)$", url)
    if m and gh_token() and not os.environ.get("KP_UPDATE_URL"):
        a = gh_assets(m.group(1), m.group(2))
        if m.group(3) not in a:
            raise RuntimeError(f"{m.group(3)} is not on GitHub yet")
        return gh_download(m.group(1), a[m.group(3)], timeout=timeout)
    req = urllib.request.Request(url, headers={"User-Agent": "KeyPresser"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def _upd_state():
    try:
        with open(os.path.join(UPD_DIR, "state.json")) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _upd_save(st):
    os.makedirs(UPD_DIR, exist_ok=True)
    tmp = os.path.join(UPD_DIR, "state.json.tmp")
    with open(tmp, "w") as f:
        json.dump(st, f, indent=1)
    os.replace(tmp, os.path.join(UPD_DIR, "state.json"))


def upd_builds(kind):
    """Stored builds, newest first: [{build, version, files{name:{size,
    sha256}}, got}]"""
    out = []
    base = os.path.join(UPD_DIR, kind)
    for d in os.listdir(base) if os.path.isdir(base) else []:
        try:
            with open(os.path.join(base, d, "meta.json")) as f:
                out.append(json.load(f))
        except (OSError, ValueError):
            pass
    return sorted(out, key=lambda m: -int(m.get("build", 0)))


def upd_current(kind):
    """The build the server hands out (meta), or None."""
    st = _upd_state().get(kind, {})
    bs = upd_builds(kind)
    want = st.get("current")
    for m in bs:
        if want is None or m["build"] == want:
            return m
    return bs[0] if bs else None


def upd_fetch(kind):
    """⬇ Get the newest build of 'pc' / 'phone' from GitHub."""
    import hashlib
    src = UPD_SRC[kind]
    try:
        a = gh_assets(src["repo"], src["tag"])
        if "version.json" not in a:
            raise RuntimeError("no version.json on GitHub yet")
        info = json.loads(gh_download(src["repo"], a["version.json"],
                                      timeout=60).decode("utf-8"))
        b = int(info.get("build", 0))
        if b <= 0:
            raise RuntimeError("version.json has no build number")
        UPD["gh"][kind] = info
        have = {m["build"] for m in upd_builds(kind)}
        if b not in have:
            folder = os.path.join(UPD_DIR, kind, str(b))
            part = folder + ".part"
            shutil.rmtree(part, ignore_errors=True)
            os.makedirs(part)
            files = {}
            names = [n for n in src["files"] if n in a]
            if not names:
                raise RuntimeError("the app file is not on GitHub yet")
            for k, n in enumerate(names):
                fp = os.path.join(part, n)
                gh_download(src["repo"], a[n], fp, progress=lambda f, k=k:
                            UPD["prog"].__setitem__(
                                kind, (k + f) / len(names)))
                h = hashlib.sha256()
                with open(fp, "rb") as f:
                    for ch in iter(lambda: f.read(1 << 20), b""):
                        h.update(ch)
                files[n] = {"size": os.path.getsize(fp),
                            "sha256": h.hexdigest()}
            meta = {"build": b, "version": info.get("version", f"{b}"),
                    "files": files, "got": time.time(),
                    "notes": info.get("notes", "")}
            with open(os.path.join(part, "meta.json"), "w") as f:
                json.dump(meta, f)
            shutil.rmtree(folder, ignore_errors=True)
            os.replace(part, folder)
        st = _upd_state()
        k_ = st.setdefault(kind, {"auto": True})
        if k_.get("auto", True):
            k_["current"] = b
        _upd_save(st)
        # keep the one in use, the newest and the one before - no more
        keep = {upd_current(kind)["build"]} | {m["build"] for m in
                                                upd_builds(kind)[:2]}
        for m in upd_builds(kind):
            if m["build"] not in keep:
                shutil.rmtree(os.path.join(UPD_DIR, kind, str(m["build"])),
                              ignore_errors=True)
        UPD["err"][kind] = ""
    except Exception as e:
        UPD["err"][kind] = str(e)
    finally:
        UPD["busy"][kind] = False
        UPD["prog"].pop(kind, None)
        UPD["t"][kind] = time.time()


def upd_fetch_bg(kind):
    if UPD["busy"].get(kind):
        return False
    UPD["busy"][kind] = True
    threading.Thread(target=upd_fetch, args=(kind,), daemon=True).start()
    return True


def _upd_loop():
    time.sleep(60)
    while True:
        for k in UPD_SRC:
            if _upd_state().get(k, {}).get("auto", True):
                upd_fetch_bg(k)
            time.sleep(5)
        time.sleep(6 * 3600)


if not os.environ.get("KP_NO_UPDATE_LOOP"):
    threading.Thread(target=_upd_loop, daemon=True).start()


def _kind_of(name):
    with LOCK:
        if (pc_state(name).get("status") or {}).get("android"):
            return "phone"
        t = next((t for t, i in PCS.items() if i["name"] == name), None)
        return "phone" if t and PCS[t].get("phone") else "pc"


@app.get("/api/update/info")
@pc_auth
def api_update_info(name):
    """The app version this server hands out to this PC / phone."""
    kind = request.args.get("kind") or _kind_of(name)
    m = upd_current(kind) if kind in UPD_SRC else None
    if not m:
        return jsonify(build=0)
    return jsonify(build=m["build"], version=m["version"],
                   files=m["files"], notes=m.get("notes", ""))


@app.get("/api/update/file")
@pc_auth
def api_update_file(name):
    """The app file itself - only to this server's own signed apps."""
    kind = request.args.get("kind") or _kind_of(name)
    fn = request.args.get("name", "")
    m = upd_current(kind) if kind in UPD_SRC else None
    if not m or fn not in m["files"]:
        return jsonify(error="not on this server"), 404
    with LOCK:
        add_log(pc_state(name), f"⬆ downloads {fn} build {m['build']}")
    return send_file(os.path.join(UPD_DIR, kind, str(m["build"]), fn),
                     as_attachment=True, download_name=fn, conditional=True)


def _app_builds():
    """{pc name: (kind, build)} of what each PC / phone runs now."""
    out = {}
    with LOCK:
        for n, st in STATE.items():
            s_ = st.get("status") or {}
            v = str(s_.get("version", ""))
            mm = re.search(r"(\d+)\s*$", v)
            out[n] = ("phone" if s_.get("android") else "pc",
                      int(mm.group(1)) if mm else 0, v,
                      time.time() - st.get("last_seen", 0) < ONLINE_SECS)
    return out


@app.get("/ui/updates")
@login_required
def ui_updates():
    st = _upd_state()
    out = {"token": bool(gh_token()),
           "token_env": bool(os.environ.get("KP_GITHUB_TOKEN")),
           "kinds": {}}
    apps = _app_builds()
    for k, src in UPD_SRC.items():
        cur = upd_current(k)
        out["kinds"][k] = {
            "name": src["name"], "repo": src["repo"],
            "builds": [{"build": m["build"], "version": m["version"],
                        "size": sum(f["size"] for f in m["files"].values()),
                        "got": m.get("got")} for m in upd_builds(k)],
            "current": cur["build"] if cur else None,
            "auto": st.get(k, {}).get("auto", True),
            "github": UPD["gh"].get(k), "busy": bool(UPD["busy"].get(k)),
            "prog": UPD["prog"].get(k), "err": UPD["err"].get(k, ""),
            "checked": UPD["t"].get(k),
            "machines": [{"name": n, "build": b, "version": v, "online": on}
                         for n, (kk, b, v, on) in sorted(apps.items())
                         if kk == k]}
    r = jsonify(out)
    r.headers["Cache-Control"] = "no-store"
    return r


@app.post("/ui/updates/<action>")
@login_required
def ui_updates_do(action):
    d = request.get_json(silent=True) or {}
    k = d.get("kind")
    if action == "token":
        t = str(d.get("token", "")).strip()
        if t and not re.match(r"^[A-Za-z0-9_\-]{20,255}$", t):
            return jsonify(ok=False, msg="that does not look like a GitHub "
                           "token")
        if t:
            fd = os.open(GH_TOKEN_FILE, os.O_WRONLY | os.O_CREAT |
                         os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(t)
            try:
                gh_assets(UPD_SRC["pc"]["repo"], UPD_SRC["pc"]["tag"])
                return jsonify(ok=True, msg="✔ token saved - GitHub answers")
            except Exception as e:
                return jsonify(ok=True, msg=f"token saved, but: {e}")
        try:
            os.remove(GH_TOKEN_FILE)
        except OSError:
            pass
        return jsonify(ok=True, msg="token removed")
    if k not in UPD_SRC:
        return jsonify(ok=False, msg="which app?"), 400
    if action == "fetch":
        return jsonify(ok=True, msg="⬇ getting it from GitHub…"
                       if upd_fetch_bg(k) else "already getting it")
    if action == "auto":
        st = _upd_state()
        st.setdefault(k, {})["auto"] = bool(d.get("on"))
        _upd_save(st)
        return jsonify(ok=True)
    if action == "use":
        b = int(d.get("build", 0))
        if b not in {m["build"] for m in upd_builds(k)}:
            return jsonify(ok=False, msg="that build is not on the server")
        st = _upd_state()
        st.setdefault(k, {})["current"] = b
        st[k]["auto"] = False          # chosen by hand: hold it
        _upd_save(st)
        return jsonify(ok=True, msg=f"✔ the server now hands out build {b} "
                       "(automatic is off)")
    if action == "push":
        cur = upd_current(k)
        if not cur:
            return jsonify(ok=False, msg="nothing on the server yet")
        sent = []
        for n, (kk, b, v, on) in _app_builds().items():
            if kk == k and on and (b < cur["build"] or d.get("all")) \
                    and (not d.get("only") or n == d["only"]):
                with LOCK:
                    st_ = pc_state(n)
                    cid = st_["next_id"]
                    st_["next_id"] += 1
                    st_["queue"].append({"id": cid, "cmd": "update_app",
                                         "build": cur["build"]})
                    add_log(st_, f"→ update_app (build {cur['build']})")
                    st_["cond"].notify_all()
                sent.append(n)
        return jsonify(ok=True, msg=(f"⬆ update sent to {len(sent)}: " +
                                     ", ".join(sent)) if sent else
                       "every online one already has it")
    return jsonify(ok=False, msg="unknown"), 400


@app.get("/updates")
@login_required
def updates_page():
    return render_template_string(UPDATES_HTML)


@app.get("/ui/server")
@login_required
def ui_server():
    """This server's version and whether GitHub has a newer server.py."""
    if request.args.get("check") or time.time() - _SRV_INFO["t"] > 600:
        try:
            _SRV_INFO["info"] = json.loads(_get_url(UPDATE_BASE +
                                                    "/version.json"))
            _SRV_INFO["err"] = ""
        except Exception as e:
            _SRV_INFO["err"] = str(e)
        _SRV_INFO["t"] = time.time()
    i = _SRV_INFO["info"] or {}
    new = i.get("server_code")
    r = jsonify(build=SERVER_BUILD, code=SERVER_CODE,
                newest=i.get("build"), notes=i.get("notes", ""),
                update=bool(new and new != SERVER_CODE),
                err=_SRV_INFO["err"])
    r.headers["Cache-Control"] = "no-store"
    return r


@app.post("/ui/server/update")
@login_required
def ui_server_update():
    """Download the newest server.py, check it, swap it in, restart."""
    import py_compile
    import tempfile
    me = os.path.abspath(__file__)
    try:
        code = _get_url(UPDATE_BASE + "/server.py", 60)
        if b"FILES_HTML" not in code or len(code) < 10000:
            raise RuntimeError("the download looks broken")
        fd, tmp = tempfile.mkstemp(suffix=".py")
        with os.fdopen(fd, "wb") as f:
            f.write(code)
        py_compile.compile(tmp, doraise=True)
        os.remove(tmp)
        with open(me, "rb") as f:
            old = f.read()
        with open(os.path.join(DATA, "server.py.bak"), "wb") as f:
            f.write(old)                         # undo: copy this back
        with open(me, "wb") as f:                # keeps owner / permissions
            f.write(code)
        try:
            spc_get_files()                      # ☁ Server PC files too
        except Exception:
            pass
    except PermissionError:
        return jsonify(ok=False, msg="no permission to write server.py - "
                       "run: chown keypresser: " + me)
    except Exception as e:
        return jsonify(ok=False, msg=f"update failed: {e}")

    def restart():
        time.sleep(1.0)
        import sys
        try:                       # free the port for the new server
            os.closerange(3, 65536)
        except Exception:
            pass
        os.execv(sys.executable, [sys.executable, me] + sys.argv[1:])
    threading.Thread(target=restart, daemon=True).start()
    return jsonify(ok=True, msg="updated - the server restarts now")


# ------------------------------------------------ ☁ Server PC
# The real KeyPresser app in a Docker box on this server (virtual screen +
# Google Chrome). Started / stopped only through the root helper
# /usr/local/sbin/kp-serverpc, which setup-server-pc.sh installs.
SPC_APP = os.path.join(HERE, "serverpc")
SPC_ROOT = os.path.join(DATA, "serverpc")
SPC_HELPER = os.environ.get("KP_SPC_HELPER", "/usr/local/sbin/kp-serverpc")
SPC_FILES = ("Dockerfile", "start.sh", "kp_linux.py", "KeyPresser.py",
             "kp-serverpc", "setup-server-pc.sh", "VERSION")
SPC_EXTRA = ("show-app.sh", "open-chrome.sh", "setup-turn.sh")     # newer files
SPC_BUSY = {}
# screen sizes of a server PC (the 📱 one is the shape of a Samsung A13)
SPC_SCREENS = {"pc": "1366x768x24", "hd": "1280x720x24",
               "big": "1600x900x24", "phone": "720x1600x24"}


def spc_slug(name):
    s = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:30].strip("-")
    return s or "pc"


def spc_run(*args, timeout=60):
    """Run the root helper. Returns (ok, text)."""
    import subprocess
    if not os.path.exists(SPC_HELPER):
        return False, "not set up yet - run setup-server-pc.sh once"
    try:
        pre = [] if os.environ.get("KP_SPC_HELPER") else ["sudo", "-n"]
        r = subprocess.run(pre + [SPC_HELPER] + list(args),
                           capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return False, "took too long"
    except Exception as e:
        return False, str(e)
    out = (r.stdout + r.stderr).strip()
    return r.returncode == 0, out[-3000:]


def spc_get_files():
    """Get the ☁ Server PC files (serverpc.tar.gz) from the release."""
    import io
    import tarfile
    data = _get_url(UPDATE_BASE + "/serverpc.tar.gz", 120)
    os.makedirs(SPC_APP, exist_ok=True)
    n = 0
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tf:
        for m in tf.getmembers():
            nm = os.path.basename(m.name)
            if not m.isfile() or nm not in SPC_FILES + SPC_EXTRA:
                continue                       # only the known files
            body = tf.extractfile(m).read()
            if nm != "KeyPresser.py":            # Linux line endings
                body = body.replace(b"\r\n", b"\n")
            tmp = os.path.join(SPC_APP, "." + nm + ".new")
            with open(tmp, "wb") as f:
                f.write(body)
            os.chmod(tmp, 0o755 if nm.endswith(".sh") or
                     nm == "kp-serverpc" else 0o644)
            os.replace(tmp, os.path.join(SPC_APP, nm))
            n += 1
    if n < 5:
        raise RuntimeError("serverpc.tar.gz looks broken")
    return n


def spc_list():
    with LOCK:
        return [(t, i) for t, i in PCS.items() if i.get("cloud")]


def spc_profiles(slug):
    d = os.path.join(SPC_ROOT, slug, "chrome")
    out = []
    try:
        for n in sorted(os.listdir(d)):
            if os.path.isfile(os.path.join(d, n, "Preferences")) and \
                    n not in ("System Profile", "Guest Profile"):
                out.append(n)
    except OSError:
        pass
    return out


def spc_vnc(tok):
    """Give a server PC its own live-view port (6101-6199) + password."""
    with LOCK:
        i = PCS[tok]
        used = {x.get("vnc_port") for t, x in PCS.items() if t != tok}
        if not i.get("vnc_port") or i["vnc_port"] in used:
            i["vnc_port"] = next(p for p in range(6101, 6200)
                                 if p not in used)
        if not i.get("vnc_pass"):
            import string
            a = string.ascii_letters + string.digits
            i["vnc_pass"] = "".join(secrets.choice(a) for _ in range(8))
        save_pcs()
        return dict(i)


def spc_vnc_secret():
    try:
        with open(os.path.join(SPC_ROOT, "vnc_secret")) as f:
            return f.read().strip()
    except OSError:
        return ""


def spc_write_env(slug, tok, url, info):
    d = os.path.join(SPC_ROOT, slug)
    os.makedirs(d, mode=0o700, exist_ok=True)
    lines = [f"KP_VNC_PORT={info.get('vnc_port', '')}",
             f"KP_VNC_PASS={info.get('vnc_pass', '')}",
             f"KP_URL={url}", f"KP_TOKEN={tok}",
             f"KP_MEM={info.get('mem', '3g')}",
             f"KP_SCREEN={info.get('screen', '1366x768x24')}"]
    fd = os.open(os.path.join(d, "kp.env"),
                 os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write("\n".join(lines) + "\n")


@app.get("/serverpc")
@login_required
def spc_page():
    return render_template_string(SPC_HTML)


@app.get("/serverpc/view/<name>")
@login_required
def spc_view(name):
    """🖥 Live browser: the server PC's screen, live (noVNC)."""
    info = next((i for t, i in spc_list() if i["name"] == name), None)
    if not info:
        return "no such server PC", 404
    sec = spc_vnc_secret()
    if not sec or not info.get("vnc_port"):
        return ("Live browser is not set up yet: update the server, then run "
                "setup-server-pc.sh again and press 🔄 Restart on the "
                "server PC."), 503
    port = int(info["vnc_port"])
    q = urllib.parse.urlencode({
        "path": f"kpvnc/{port}/websockify", "autoconnect": 1,
        "reconnect": 1, "resize": "scale", "password": info["vnc_pass"],
        "show_dot": 1})
    page = render_template_string(SPC_VIEW_HTML, name=name,
                                  src=f"/kpvnc/{port}/vnc.html?{q}")
    r = app.response_class(page)
    r.headers["Cache-Control"] = "no-store"
    r.set_cookie("kpvnc", sec, path="/kpvnc", secure=request.is_secure or
                 request.headers.get("X-Forwarded-Proto") == "https",
                 httponly=True, samesite="Lax", max_age=12 * 3600)
    return r


@app.get("/ui/serverpc")
@login_required
def ui_spc():
    ok, ver = spc_run("version", timeout=10)
    have = {f: os.path.exists(os.path.join(SPC_APP, f)) for f in SPC_FILES}
    try:
        with open(os.path.join(SPC_APP, "VERSION")) as f:
            want = f.read().strip()
    except OSError:
        want = ""
    info = {}
    if ok:
        _, txt = spc_run("info", timeout=20)
        for ln in txt.splitlines():
            k, _, v = ln.partition("=")
            info.setdefault(k.strip(), []).append(v.strip())
    pcs = []
    for t, i in spc_list():
        slug = i["cloud"]
        st = ""
        if ok:
            _, st = spc_run("status", slug, timeout=20)
        pcs.append({"name": i["name"], "slug": slug, "status": st,
                    "busy": SPC_BUSY.get(slug, ""),
                    "online": summary(i["name"])["online"],
                    "mem": i.get("mem", "3g"),
                    "screen": i.get("screen", "1366x768x24")[:-3],
                    "vnc": bool(i.get("vnc_port")) and bool(spc_vnc_secret()),
                    "profiles": spc_profiles(slug)})
    return jsonify(ready=ok, helper=ver if ok else "", why="" if ok else ver,
                   files=have, want=want, info=info, pcs=pcs,
                   setup=f"sudo bash {SPC_APP}/setup-server-pc.sh",
                   here_ok=HERE == "/opt/keypresser")


def _spc_bg(slug, fn):
    def work():
        try:
            fn()
        finally:
            SPC_BUSY.pop(slug, None)
    threading.Thread(target=work, daemon=True).start()


@app.post("/ui/serverpc/<action>")
@login_required
def ui_spc_action(action):
    d = request.get_json(silent=True) or {}
    if action == "files":
        try:
            n = spc_get_files()
        except Exception as e:
            return jsonify(ok=False, msg=f"✖ {e}")
        return jsonify(ok=True, msg=f"✔ got {n} files")
    if action == "build":
        if SPC_BUSY.get("_build"):
            return jsonify(ok=False, msg="already building")
        SPC_BUSY["_build"] = "building…"

        def b():
            ok, out = spc_run("build", timeout=1800)
            SPC_BUSY["_last_build"] = ("✔ built" if ok else "✖ ") + \
                ("" if ok else out[-400:])
        _spc_bg("_build", b)
        return jsonify(ok=True, msg="building the browser box - a few minutes")
    if action == "add":
        name = (d.get("name") or "").strip()
        url = (d.get("url") or "").strip().rstrip("/")
        if not name or len(name) > 40 or any(c in name for c in "/\\?#<>\"'"):
            return jsonify(ok=False, msg="name: letters, numbers, - and spaces")
        if not re.match(r"^https?://[A-Za-z0-9.:\-\[\]]+$", url):
            return jsonify(ok=False, msg="bad server address")
        slug = spc_slug(name)
        with LOCK:
            if any(i["name"] == name for i in PCS.values()):
                return jsonify(ok=False, msg="that name exists")
            if any(i.get("cloud") == slug for i in PCS.values()):
                return jsonify(ok=False, msg="pick another name")
            tok = "kp_" + secrets.token_urlsafe(24)
            PCS[tok] = {"name": name, "created": time.time(), "cloud": slug,
                        "url": url}
            save_pcs()
        info = spc_vnc(tok)
        try:
            spc_write_env(slug, tok, url, info)
        except Exception as e:
            return jsonify(ok=False, msg=f"✖ {e} - run setup-server-pc.sh")
        SPC_BUSY[slug] = "starting…"
        _spc_bg(slug, lambda: spc_run("start", slug, timeout=1800))
        return jsonify(ok=True, msg="☁ starting - the first time takes a "
                       "few minutes", name=name)
    name = d.get("name", "")
    tok, info = next(((t, i) for t, i in spc_list() if i["name"] == name),
                     (None, None))
    if not info:
        return jsonify(ok=False, msg="no such server PC")
    slug = info["cloud"]
    if action == "screen":
        sz = SPC_SCREENS.get(str(d.get("size", "")))
        if not sz:
            return jsonify(ok=False, msg="unknown size")
        with LOCK:
            PCS[tok]["screen"] = sz
            save_pcs()
        info = spc_vnc(tok)
        spc_write_env(slug, tok, info.get("url", ""), info)
        SPC_BUSY[slug] = "starting…"
        _spc_bg(slug, lambda: spc_run("start", slug, timeout=1800))
        return jsonify(ok=True, msg="screen changed - restarting (20 s)")
    if action in ("start", "restart"):
        if "mem" in d and re.match(r"^[1-6]g$", str(d["mem"])):
            with LOCK:
                PCS[tok]["mem"] = d["mem"]
                save_pcs()
        info = spc_vnc(tok)
        spc_write_env(slug, tok, info.get("url", ""), info)
        SPC_BUSY[slug] = "starting…"
        _spc_bg(slug, lambda: spc_run("start", slug, timeout=1800))
        return jsonify(ok=True, msg="starting…")
    if action in ("stop", "chrome-off", "logs"):
        ok, out = spc_run(action, slug, timeout=60)
        return jsonify(ok=ok, msg=out if action != "logs" else "", logs=out)
    if action == "login":
        prof = (d.get("profile") or "").strip()
        if not re.match(r"^[A-Za-z0-9][A-Za-z0-9 _.@-]{0,39}$", prof):
            return jsonify(ok=False, msg="profile name: letters, numbers, "
                           "- _ . @ (up to 40)")
        ok, out = spc_run("login", slug, prof, timeout=30)
        return jsonify(ok=ok, msg=out if not ok else
                       "✔ Chrome opened - log in in 🖥 Live browser")
    if action == "remove":
        code = str(d.get("code", ""))
        if not hmac.compare_digest(code.encode(), DELETE_CODE.encode()):
            time.sleep(1)
            return jsonify(ok=False, msg="wrong code")
        ok, out = spc_run("remove", slug, timeout=120)
        with LOCK:
            PCS.pop(tok, None)
            save_pcs()
            STATE.pop(name, None)
        return jsonify(ok=True, msg="removed" + ("" if ok else f" ({out})"))
    return jsonify(ok=False, msg="unknown")



# ------------------------------------------------ 📷 Live camera (WebRTC)
# Live camera + sound from a phone straight to the browser (WebRTC). The
# server only passes the short setup messages (offer / answer / network
# candidates) between the two. Video and sound are never stored here; when
# the phone can't reach the browser directly they pass live through the
# TURN relay (coturn, set up by setup-turn.sh) and are not kept there either.
CAM = {}                               # sid -> session
CAM_COND = threading.Condition()
CAM_IDLE = 60                          # no poll from the page for 60 s = end
CAM_MAX = 6 * 3600


def turn_conf():
    try:
        with open(os.path.join(DATA, "turn.json")) as f:
            return json.load(f)
    except Exception:
        return {}


def ice_servers():
    """STUN + TURN for both sides. TURN logins last 2 h (coturn REST
    style: user = expiry time, password = HMAC of it with the secret)."""
    import base64
    import hashlib
    t = turn_conf()
    host, port = t.get("host"), int(t.get("port") or 3478)
    if not (host and t.get("secret")):
        return [{"urls": ["stun:stun.l.google.com:19302"]}]
    user = f"{int(time.time()) + 7200}:kp"
    cred = base64.b64encode(hmac.new(t["secret"].encode(), user.encode(),
                                     hashlib.sha1).digest()).decode()
    return [{"urls": [f"stun:{host}:{port}"]},
            {"urls": [f"turn:{host}:{port}?transport=udp",
                      f"turn:{host}:{port}?transport=tcp"],
             "username": user, "credential": cred}]


def _cam_gc():
    now = time.time()
    for sid in [k for k, c in CAM.items()
                if now - c["web_seen"] > CAM_IDLE or now - c["t0"] > CAM_MAX]:
        CAM.pop(sid, None)


def _cam_put(sid, side, msg):
    with CAM_COND:
        c = CAM.get(sid)
        if not c:
            return False
        box = c["to_" + side]
        box.append(msg)
        if len(box) > 300:
            del box[:100]
            c["drop_" + side] += 100
        CAM_COND.notify_all()
        return True


def _cam_get(sid, side, after, wait):
    """Messages for one side after number `after` (waits up to `wait` s)."""
    end = time.time() + wait
    with CAM_COND:
        while True:
            c = CAM.get(sid)
            if not c:
                return None, 0
            c[("web" if side == "web" else "phone") + "_seen"] = time.time()
            box, base = c["to_" + side], c["drop_" + side]
            i = max(0, after - base)
            if i < len(box) or time.time() >= end:
                return box[i:], base + len(box)
            CAM_COND.wait(min(1.0, end - time.time()))


def _cam_msg():
    d = request.get_json(silent=True) or {}
    if len(request.get_data()) > 65536 or not isinstance(d, dict) or \
            d.get("type") not in ("offer", "answer", "cand", "ctl", "bye",
                                  "state"):
        return None
    return d


@app.get("/cam/<name>")
@login_required
def cam_page(name):
    pc_by_name(name)
    return render_template_string(CAM_HTML, name=name)


@app.post("/ui/cam/<name>/start")
@login_required
def ui_cam_start(name):
    pc_by_name(name)
    d = request.get_json(silent=True) or {}
    opts = {"cam": "front" if d.get("cam") == "front" else "back",
            "q": d.get("q") if d.get("q") in ("low", "mid", "high") else "mid",
            "mic": d.get("mic", True) is not False}
    if d.get("src") == "screen":           # 🚀 fast live screen (PC)
        opts = {"src": "screen", "q": opts["q"]}
    sid = secrets.token_urlsafe(16)
    ice = ice_servers()
    with CAM_COND:
        _cam_gc()
        for k in [k for k, c in CAM.items() if c["name"] == name]:
            CAM.pop(k)                        # one live camera per phone
        now = time.time()
        CAM[sid] = {"name": name, "t0": now, "web_seen": now,
                    "phone_seen": 0, "to_web": [], "to_phone": [],
                    "drop_web": 0, "drop_phone": 0, "opts": opts}
    with LOCK:
        st = pc_state(name)
        cid = st["next_id"]
        st["next_id"] += 1
        st["queue"].append({"id": cid, "cmd": "cam_start", "sid": sid,
                            "ice": ice, **opts})
        st["quick_until"] = max(st.get("quick_until", 0), time.time() + 60)
        if opts.get("src") == "screen":
            add_log(st, f"→ 🚀 fast live screen ({opts['q']})")
        else:
            add_log(st, f"→ 📷 live camera ({opts['cam']}, {opts['q']}"
                        f"{', sound' if opts['mic'] else ''})")
        st["cond"].notify_all()
    return jsonify(sid=sid, ice=ice, id=cid,
                   relay=bool(turn_conf().get("secret")))


@app.post("/ui/cam/<sid>/send")
@login_required
def ui_cam_send(sid):
    m = _cam_msg()
    if m is None:
        return jsonify(ok=False, error="bad message"), 400
    return jsonify(ok=_cam_put(sid, "phone", m))


@app.get("/ui/cam/<sid>/recv")
@login_required
def ui_cam_recv(sid):
    msgs, n = _cam_get(sid, "web", int(request.args.get("after", 0) or 0),
                       min(20.0, float(request.args.get("wait", 15) or 0)))
    if msgs is None:
        return jsonify(ended=True, msgs=[], n=0)
    with CAM_COND:
        c = CAM.get(sid) or {}
        ph = c.get("phone_seen", 0)
    return jsonify(msgs=msgs, n=n, phone=bool(ph) and time.time() - ph < 30)


@app.post("/ui/cam/<sid>/stop")
@login_required
def ui_cam_stop(sid):
    with CAM_COND:
        c = CAM.pop(sid, None)
        CAM_COND.notify_all()
    if c:
        with LOCK:
            st = pc_state(c["name"])
            cid = st["next_id"]
            st["next_id"] += 1
            st["queue"].append({"id": cid, "cmd": "cam_stop", "sid": sid})
            add_log(st, "→ 📷 live camera off")
            st["cond"].notify_all()
    return jsonify(ok=True)


def _cam_mine(name, sid):
    with CAM_COND:
        c = CAM.get(sid)
        return bool(c) and c["name"] == name


@app.post("/api/cam/<sid>/send")
@pc_auth
def api_cam_send(name, sid):
    if not _cam_mine(name, sid):
        return jsonify(ok=False, ended=True)
    m = _cam_msg()
    if m is None:
        return jsonify(ok=False, error="bad message"), 400
    return jsonify(ok=_cam_put(sid, "web", m))


@app.get("/api/cam/<sid>/recv")
@pc_auth
def api_cam_recv(name, sid):
    if not _cam_mine(name, sid):
        return jsonify(ended=True, msgs=[], n=0)
    msgs, n = _cam_get(sid, "phone", int(request.args.get("after", 0) or 0),
                       min(20.0, float(request.args.get("wait", 15) or 0)))
    if msgs is None:
        return jsonify(ended=True, msgs=[], n=0)
    return jsonify(msgs=msgs, n=n)


@app.get("/pc/<name>")
@login_required
def pc_page(name):
    t = pc_by_name(name)
    return render_template_string(PC_HTML, name=name,
                                  cloud=bool(PCS[t].get("cloud")),
                                  phone=_kind_of(name) == "phone")


@app.get("/ui/pcs")
@login_required
def ui_pcs():
    with LOCK:
        return jsonify([summary(i["name"]) for i in PCS.values()])


@app.post("/ui/pcs")
@login_required
def ui_add_pc():
    name = (request.get_json(silent=True) or {}).get("name", "").strip()
    if not name or len(name) > 40 or any(c in name for c in "/\\?#<>\"'"):
        return jsonify(error="name: letters, numbers, - and spaces"), 400
    with LOCK:
        if any(i["name"] == name for i in PCS.values()):
            return jsonify(error="that name exists"), 400
        tok = "kp_" + secrets.token_urlsafe(24)
        PCS[tok] = {"name": name, "created": time.time()}
        save_pcs()
    return jsonify(name=name, token=tok)


DELETE_CODE = os.environ.get("KP_DELETE_CODE", "8989")


@app.delete("/ui/pc/<name>")
@login_required
def ui_del_pc(name):
    code = str((request.get_json(silent=True) or {}).get("code", ""))
    if not hmac.compare_digest(code.encode(), DELETE_CODE.encode()):
        time.sleep(1)                       # slow down guessing
        return jsonify(ok=False, error="wrong code - the PC is not deleted"), \
            403
    with LOCK:
        t = pc_by_name(name)
        slug = PCS[t].get("cloud")
        del PCS[t]
        save_pcs()
        STATE.pop(name, None)
    if slug:                         # ☁ also stop + delete its box
        threading.Thread(target=spc_run, args=("remove", slug),
                         kwargs={"timeout": 120}, daemon=True).start()
    return jsonify(ok=True)


@app.get("/ui/pc/<name>/state")
@login_required
def ui_state(name):
    pc_by_name(name)
    with LOCK:
        st = pc_state(name)
        if request.args.get("live") == "1":            # page is watching
            st["live_until"] = time.time() + LIVE_SECS
            st["cond"].notify_all()
        if request.args.get("quick") == "1":   # file editor: fast commands,
            st["quick_until"] = time.time() + 60          # no pictures
            st["cond"].notify_all()
        return jsonify(summary(name))


@app.post("/ui/pc/<name>/live")
@login_required
def ui_live(name):
    pc_by_name(name)
    on = bool((request.get_json(silent=True) or {}).get("on"))
    with LOCK:
        st = pc_state(name)
        st["live_until"] = time.time() + LIVE_SECS if on else 0
        add_log(st, "⚡ live ON" if on else "⚡ live off")
        st["cond"].notify_all()
    return jsonify(ok=True)


@app.post("/ui/pc/<name>/cmd")
@login_required
def ui_cmd(name):
    pc_by_name(name)
    d = request.get_json(silent=True) or {}
    cmd = d.get("cmd", "")
    if cmd not in APP_CMDS | KEY_CMDS:
        return jsonify(error="unknown command"), 400
    args = {k: v for k, v in d.items() if k != "cmd"}
    with LOCK:
        st = pc_state(name)
        cid = st["next_id"]
        st["next_id"] += 1
        st["queue"].append({"id": cid, "cmd": cmd, **args})
        st["quick_until"] = max(st.get("quick_until", 0),
                                time.time() + 60)    # answer fast
        if cmd == "shot" and "every" in args:
            st["shot_cfg"] = {"every": args.get("every"),
                              "smart": bool(args.get("smart"))}
        shown = {k: v for k, v in args.items() if k != "text"}
        if cmd not in ("key", "type", "scroll", "swipe"):     # no log flood
            add_log(st, f"→ {cmd} {json.dumps(shown) if shown else ''}"
                    .strip())
        st["cond"].notify_all()
    return jsonify(id=cid)


@app.get("/ui/pc/<name>/ack/<cid>")
@login_required
def ui_ack(name, cid):
    pc_by_name(name)
    with LOCK:
        return jsonify(pc_state(name)["acks"].get(str(cid)) or {})


@app.get("/ui/pc/<name>/stream.mjpg")
@login_required
def ui_stream(name):
    """Live screen as one MJPEG stream (the browser shows every picture
    the moment it arrives)."""
    pc_by_name(name)

    def gen():
        last = 0.0
        end = time.time() + 600                # 10 min, then the page reconnects
        while time.time() < end:
            with LOCK:
                st = pc_state(name)
                if st["live_until"] < time.time():
                    break
                t_ = time.time() + 5
                while st["shot_time"] <= last and time.time() < t_:
                    st["cond"].wait(t_ - time.time())
                img, last_new = st["shot"], st["shot_time"]
            if not img or last_new <= last:
                continue
            last = last_new
            yield (b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                   + str(len(img)).encode() + b"\r\n\r\n" + img + b"\r\n")
    return Response(gen(), mimetype="multipart/x-mixed-replace; boundary=frame",
                    headers={"Cache-Control": "no-store",
                             "X-Accel-Buffering": "no"}, direct_passthrough=True)


@app.get("/ui/pc/<name>/smart")
@login_required
def ui_smart(name):
    pc_by_name(name)
    return smart_payload(name, int(request.args.get("after", 0) or 0))


def smart_payload(name, after):
    """New squares since `after` (or everything from the last full
    picture). Binary: 4 bytes header length, JSON header, the JPEGs."""
    end = time.time() + 3.0
    with LOCK:
        st = pc_state(name)
        sm = st.setdefault("smart", {"frames": [], "need_key": True,
                                     "sid": 0})
        st["live_until"] = max(st["live_until"], time.time() + LIVE_SECS)
        while True:
            fs = sm["frames"]
            if fs and fs[-1]["sid"] > after:
                break
            if not fs:
                sm["need_key"] = True
            if time.time() >= end:
                break
            st["cond"].wait(end - time.time())
        fs = sm["frames"]
        if fs and after < fs[0]["sid"]:
            out = list(fs)                     # start again from the key
        else:
            out = [f for f in fs if f["sid"] > after]
    head = json.dumps({"frames": [
        dict({k: f[k] for k in ("sid", "kind", "tiles", "tile", "per",
                                 "size")}, len=len(f["data"])) for f in out]}
    ).encode()
    body = len(head).to_bytes(4, "big") + head + b"".join(
        f["data"] for f in out)
    return Response(body, mimetype="application/octet-stream",
                    headers={"Cache-Control": "no-store"})


# ------------------------------------------------------------ 🔗 guest links
@app.post("/ui/pc/<name>/guest")
@login_required
def ui_guest_new(name):
    """A view-only link to this PC's live screen that ends by itself."""
    pc_by_name(name)
    d = request.get_json(silent=True) or {}
    try:
        mins = max(1, min(60 * 24 * 30, int(float(d.get("minutes", 10)))))
    except (TypeError, ValueError):
        return jsonify(error="minutes must be a number"), 400
    tok = secrets.token_urlsafe(24)
    now = time.time()
    with LOCK:
        GUESTS[_ghash(tok)] = {"pc": name, "exp": now + mins * 60,
                               "created": now,
                               "label": str(d.get("label", ""))[:60]}
        save_guests()
    return jsonify(ok=True, path="/g/" + tok, exp=now + mins * 60)


@app.get("/ui/pc/<name>/guests")
@login_required
def ui_guests(name):
    pc_by_name(name)
    now = time.time()
    with LOCK:
        out = [{"id": k[:16], "exp": g["exp"], "created": g["created"],
                "label": g.get("label", ""), "left": round(g["exp"] - now)}
               for k, g in GUESTS.items() if g["pc"] == name and
               g["exp"] > now]
    out.sort(key=lambda x: x["exp"])
    return jsonify(out=out, now=now)


@app.delete("/ui/guest/<gid>")
@login_required
def ui_guest_del(gid):
    with LOCK:
        ks = [k for k in GUESTS if k.startswith(gid) and len(gid) >= 16]
        for k in ks:
            del GUESTS[k]
        save_guests()
    return jsonify(ok=bool(ks))


def _guest(tok):
    g = GUESTS.get(_ghash(tok))
    if not g or g["exp"] < time.time():
        return None
    if not any(i["name"] == g["pc"] for i in PCS.values()):
        return None                                   # PC was deleted
    return g


def _guest_watch(name):
    """Someone is watching: keep pictures on, smart mode for guests."""
    st = pc_state(name)
    st["live_until"] = time.time() + LIVE_SECS
    if st.get("shot_cfg") is None:     # nobody picked a speed: smart 10/s
        cid = st["next_id"]
        st["next_id"] += 1
        st["queue"].append({"id": cid, "cmd": "shot", "every": 0.1,
                            "smart": True})
        st["shot_cfg"] = {"every": 0.1, "smart": True}
        add_log(st, "→ guest link: smart live 10/s")
    st["cond"].notify_all()


@app.get("/g/<tok>")
def guest_page(tok):
    g = _guest(tok)
    if not g:
        return Response(GUEST_GONE, status=410, mimetype="text/html")
    return render_template_string(GUEST_HTML, name=g["pc"])


@app.get("/g/<tok>/info")
def guest_info(tok):
    g = _guest(tok)
    if not g:
        return jsonify(error="ended"), 410
    with LOCK:
        st = pc_state(g["pc"])
        _guest_watch(g["pc"])
        online = bool(st["last_seen"]) and \
            time.time() - st["last_seen"] < ONLINE_SECS
    r = jsonify(pc=g["pc"], left=round(g["exp"] - time.time()),
                online=online)
    r.headers["Cache-Control"] = "no-store"
    return r


@app.get("/g/<tok>/smart")
def guest_smart(tok):
    g = _guest(tok)
    if not g:
        return jsonify(error="ended"), 410
    with LOCK:
        _guest_watch(g["pc"])
    return smart_payload(g["pc"], int(request.args.get("after", 0) or 0))


@app.route("/ui/settings", methods=["GET", "POST"])
@login_required
def ui_settings():
    if request.method == "POST":
        d = request.get_json(silent=True) or {}
        if "strict" in d:
            SRV_SET["strict"] = bool(d["strict"])
            save_srv_set()
    return jsonify(SRV_SET)


@app.route("/ui/pc/<name>/steppics", methods=["GET", "DELETE"])
@login_required
def ui_steppics(name):
    pc_by_name(name)
    with LOCK:
        st = pc_state(name)
        if request.method == "DELETE":
            st["steppics"] = []
            return jsonify(ok=True)
        after = int(request.args.get("after", 0) or 0)
        out = [dict({k: p[k] for k in ("id", "t", "label", "ok",
                                       "project")},
                    kb=len(p["data"]) // 1024)
               for p in st.get("steppics", []) if p["id"] > after]
    r = jsonify(pics=out[::-1])
    r.headers["Cache-Control"] = "no-store"
    return r


@app.get("/ui/pc/<name>/steppic/<int:pid>.jpg")
@login_required
def ui_steppic(name, pid):
    pc_by_name(name)
    with LOCK:
        p = next((x for x in pc_state(name).get("steppics", [])
                  if x["id"] == pid), None)
    if not p:
        return jsonify(error="gone"), 404
    r = Response(p["data"], mimetype="image/jpeg")
    r.headers["Cache-Control"] = "max-age=3600"
    if request.args.get("dl"):
        fn = (f"{name} {time.strftime('%Y-%m-%d %H-%M-%S', time.localtime(p['t']))}"
              ".jpg")
        r.headers["Content-Disposition"] = ("attachment; filename*=UTF-8''" +
                                            urllib.parse.quote(fn))
    return r


@app.get("/ui/pc/<name>/runresult")
@login_required
def ui_runresult(name):
    pc_by_name(name)
    with LOCK:
        r = pc_state(name).get("runres")
    want = request.args.get("id")
    if not r or (want and str(r.get("id")) != want):
        return jsonify(wait=True)
    return jsonify(r)


@app.get("/ui/runpop.js")
@login_required
def ui_runpop_js():
    r = Response(RUNPOP_JS, mimetype="application/javascript")
    r.headers["Cache-Control"] = "no-store"
    return r


@app.get("/ui/pc/<name>/hd.jpg")
@login_required
def ui_hd(name):
    pc_by_name(name)
    with LOCK:
        st = pc_state(name)
        data, t = st.get("hd"), st.get("hd_time", 0)
    if not data:
        return jsonify(error="no HD picture yet"), 404
    fn = f"{name} {time.strftime('%Y-%m-%d %H-%M-%S', time.localtime(t))}.jpg"
    r = Response(data, mimetype="image/jpeg")
    r.headers["Cache-Control"] = "no-store"
    r.headers["Content-Disposition"] = (
        ("attachment" if request.args.get("dl") else "inline") +
        "; filename*=UTF-8''" + urllib.parse.quote(fn))
    return r


@app.get("/ui/pc/<name>/shot.jpg")
@login_required
def ui_shot(name):
    pc_by_name(name)
    after = float(request.args.get("after", 0) or 0)
    end = time.time() + 3.0
    with LOCK:
        st = pc_state(name)
        if after:                     # wait for a newer picture (live)
            while st["shot_time"] <= after and time.time() < end:
                st["cond"].wait(end - time.time())
        img, t = st["shot"], st["shot_time"]
    if not img:
        abort(404)
    return Response(img, mimetype="image/jpeg",
                    headers={"Cache-Control": "no-store",
                             "X-Shot-Time": f"{t:.3f}"})


# ------------------------------------------------------------ pages
RUNPOP_JS = r"""// 📋 Result of ▶ Run from the server: what the step did, read, found and set.
(function(){
const E=s=>String(s==null?'':s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const css=`.rp-ov{position:fixed;inset:0;background:#0f172a99;z-index:9999;display:flex;align-items:center;justify-content:center;padding:12px}
.rp{background:#fff;color:#0f172a;border-radius:16px;max-width:900px;width:100%;max-height:92vh;display:flex;flex-direction:column;box-shadow:0 20px 60px #0006;font:14px system-ui,sans-serif}
.rp-h{padding:14px 18px;border-bottom:1px solid #e2e8f0;display:flex;gap:10px;align-items:center}
.rp-h b{font-size:17px;flex:1}.rp-b{padding:12px 18px;overflow:auto}
.rp h4{margin:14px 0 6px;font-size:13px;color:#475569;text-transform:uppercase;letter-spacing:.04em}
.rp ol{margin:0;padding-left:22px}.rp li{margin:3px 0}
.rp pre{white-space:pre-wrap;word-break:break-word;background:#f1f5f9;border-radius:10px;padding:10px;margin:6px 0;max-height:300px;overflow:auto;font:13px ui-monospace,Consolas,monospace}
.rp .rd{border:1px solid #e2e8f0;border-radius:12px;padding:8px 10px;margin:8px 0}
.rp .tag{display:inline-block;border-radius:99px;padding:1px 9px;font-size:12px;font-weight:600}
.rp .ok{background:#dcfce7;color:#166534}.rp .no{background:#fee2e2;color:#991b1b}.rp .mu{color:#64748b;font-size:12px}
.rp button{border:0;border-radius:10px;padding:7px 12px;background:#e2e8f0;cursor:pointer;font:inherit}
.rp button.p{background:#4f46e5;color:#fff}.rp img{max-width:100%;border-radius:10px;border:1px solid #e2e8f0;cursor:zoom-in}
.rp-f{padding:10px 18px;border-top:1px solid #e2e8f0;display:flex;gap:8px;justify-content:flex-end}
.rp-chip{position:fixed;right:16px;bottom:16px;z-index:9998;background:#1e1b4b;color:#fff;border-radius:12px;padding:10px 14px;font:14px system-ui;box-shadow:0 8px 24px #0005;display:flex;gap:10px;align-items:center}
.rp-chip button{border:0;border-radius:8px;padding:4px 9px;cursor:pointer}`;
const st=document.createElement('style');st.textContent=css;document.head.appendChild(st);
function asText(r){let t=`${r.ok?'✔':'✖'} ${r.title}\n${r.end||''} · ${r.took}s\n`;
 if(r.did&&r.did.length)t+='\nWhat it did:\n'+r.did.map((x,i)=>`${i+1}. ${x}`).join('\n')+'\n';
 for(const d of r.reads||[])t+=`\n${d.ok?'✔':'✖'} ${d.rule||''} ${d.src?'('+d.src+')':''} → ${d.action||''}\n${d.text||''}\n`;
 if(r.changed&&r.changed.length)t+='\nVariables:\n'+r.changed.map(v=>`{${v.name}} = ${v.new}`).join('\n')+'\n';return t}
function copy(t,b){navigator.clipboard&&navigator.clipboard.writeText(t).then(()=>{if(b){const o=b.textContent;b.textContent='✔ Copied';setTimeout(()=>b.textContent=o,1200)}})}
window.showRunPop=function(r){const o=document.createElement('div');o.className='rp-ov';
 const did=(r.did||[]).length?`<h4>What it did</h4><ol>${r.did.map(x=>`<li>${E(x)}</li>`).join('')}</ol>`:'';
 const reads=(r.reads||[]).length?`<h4>What it read / found</h4>`+r.reads.map((d,i)=>`<div class=rd>
   <span class="tag ${d.ok?'ok':'no'}">${d.ok?'✔ yes':'✖ no'}</span> <b>${E(d.rule)}</b> <span class=mu>${E(d.src)}${d.action?' → '+E(d.action):''}</span>
   ${d.text?`<pre>${E(d.text)}</pre><button data-c="r${i}">⧉ Copy text</button>`:''}</div>`).join(''):'';
 const vars=(r.changed||[]).length?`<h4>Variables it set</h4>`+r.changed.map((v,i)=>`<div class=rd><b>{${E(v.name)}}</b>
   ${v.old!=null&&v.old!==''?`<span class=mu>was “${E(String(v.old).slice(0,80))}”</span>`:'<span class=mu>new</span>'}
   <pre>${E(v.new)}</pre><button data-c="v${i}">⧉ Copy</button></div>`).join(''):'';
 const pic=r.pic?`<h4>Screen after</h4><img src="data:image/jpeg;base64,${r.pic}" onclick="window.open().document.write('<img src=&quot;'+this.src+'&quot; style=max-width:100%>')">`:'';
 const none=!did&&!reads&&!vars?'<p class=mu>The step ran - nothing was read or set.</p>':'';
 o.innerHTML=`<div class=rp><div class=rp-h><span class="tag ${r.ok?'ok':'no'}">${r.ok?'✔ Done':'✖ Stopped'}</span><b>▶ ${E(r.title)}</b>
  <span class=mu>${E(r.pc||'')} · ${r.took}s</span></div><div class=rp-b><div class=mu>${E(r.end)}</div>${none}${reads}${vars}${did}${pic}</div>
  <div class=rp-f><button data-c="all">⧉ Copy all</button><button class=p data-x=1>Close</button></div></div>`;
 o.addEventListener('click',e=>{const b=e.target.closest('button');
  if(e.target===o||(b&&b.dataset.x)){o.remove();return}
  if(b&&b.dataset.c){const c=b.dataset.c;copy(c=='all'?asText(r):c[0]=='r'?r.reads[+c.slice(1)].text:r.changed[+c.slice(1)].new,b)}});
 document.body.appendChild(o)};
const enc=encodeURIComponent;
window.runWatch=async function(pc,id,title){let chip=document.createElement('div');chip.className='rp-chip';
 chip.innerHTML=`<span>⏳ Running ${E(title||'the step')} on ${E(pc)}…</span><button>✕</button>`;
 let gone=false;chip.querySelector('button').onclick=()=>{gone=true;chip.remove()};document.body.appendChild(chip);
 for(let i=0;i<1200&&!gone;i++){await new Promise(z=>setTimeout(z,i<20?800:1500));
  let r;try{r=await (await fetch('/ui/pc/'+enc(pc)+'/runresult?id='+enc(id))).json()}catch(e){continue}
  if(r&&r.title){chip.remove();r.pc=pc;showRunPop(r);return}}
 chip.remove()};
window.lastRun=async function(pc){const r=await (await fetch('/ui/pc/'+enc(pc)+'/runresult')).json();
 if(r&&r.title){r.pc=pc;showRunPop(r)}else alert('No ▶ Run result yet on '+pc)};
})();
"""

BASE_CSS = """
*{box-sizing:border-box}body{margin:0;font-family:Segoe UI,Roboto,Arial,sans-serif;
background:#f4f6fd;color:#1e293b}
header{background:#312e81;color:#fff;padding:12px 16px;display:flex;align-items:center;
gap:12px}header a{color:#fff;text-decoration:none}
.bar{height:5px;background:linear-gradient(90deg,#4f46e5,#7c3aed,#db2777,#f97316)}
main{padding:14px;max-width:1200px;margin:auto}
.card{background:#fff;border-radius:14px;padding:14px;margin-bottom:12px;
box-shadow:0 1px 3px #0001}
button{border:0;border-radius:10px;padding:10px 14px;font-weight:600;font-size:15px;
cursor:pointer;background:#e9edfb;color:#3730a3}button:hover{background:#dbe2fb}
button.go{background:#059669;color:#fff}button.stop{background:#e11d48;color:#fff}
button.main{background:#4f46e5;color:#fff}
input,select{font-size:16px;padding:9px;border:2px solid #d5dcf2;border-radius:10px}
.dot{display:inline-block;width:11px;height:11px;border-radius:50%;margin-right:6px}
.running{background:#10b981}.paused{background:#f59e0b}.stopped{background:#94a3b8}
.offline{background:#e11d48}
.muted{color:#64748b;font-size:13px}.schedbox{display:flex;gap:10px;align-items:center;margin-top:10px;background:#eef2ff;border:1px solid #c7d2fe;border-radius:12px;padding:8px 12px}.aibox{margin-top:10px;border:1px solid #c7d2fe;background:#eef2ff;border-radius:12px;padding:10px 12px}
.aibox.bad{border-color:#fecaca;background:#fef2f2}.aibox pre{white-space:pre-wrap;word-break:break-word;margin:8px 0 0;font:14px/1.45 system-ui,sans-serif;max-height:320px;overflow:auto;background:#fff;border-radius:10px;padding:10px}.grid{display:grid;gap:12px}
html,body{overflow-x:hidden}input,select{min-width:0;max-width:100%}
.row{display:flex;flex-wrap:wrap;gap:6px;align-items:center}
@media(max-width:640px){main{padding:8px}.card{padding:12px;border-radius:12px}
button{padding:9px 11px;font-size:14px}header{padding:10px 12px;gap:8px}
input,select{font-size:16px;padding:8px}}
"""

LOGIN_HTML = """<!doctype html><html><head><meta name=viewport
content="width=device-width,initial-scale=1"><title>KeyPresser login</title>
<style>""" + BASE_CSS + """</style></head><body><header>⌨ KeyPresser server</header>
<div class=bar></div><main><div class=card style="max-width:380px;margin:40px auto">
<h2>Login</h2><form method=post><input type=password name=password autofocus
placeholder=Password style="width:100%"><br><br><button class=main>Login</button>
<p style="color:#e11d48">{{err}}</p></form></div></main></body></html>"""

HOME_HTML = """<!doctype html><html><head><meta name=viewport
content="width=device-width,initial-scale=1"><title>KeyPresser PCs</title>
<style>""" + BASE_CSS + """
.pcs{grid-template-columns:repeat(auto-fill,minmax(min(280px,100%),1fr))}
.pc{cursor:pointer}.pc h3{margin:0 0 6px}</style></head><body>
<header><b>⌨ KeyPresser</b><span style="flex:1"></span>
<span id=srv class=muted style="color:#c7d2fe;font-size:12px"></span>
<a href=/library style="background:#ffffff1f;padding:7px 10px;border-radius:10px">📚 Library</a>
<a href=/serverpc style="background:#ffffff1f;padding:7px 10px;border-radius:10px">☁ Server PC</a>
<a href=/updates style="background:#ffffff1f;padding:7px 10px;border-radius:10px">⬆ Updates</a>
<button id=srvup style="display:none;background:linear-gradient(135deg,#22c55e,#16a34a);color:#fff" onclick="srvUpdate()">⬆ Update server</button>
<a href=/logout>Logout</a></header>
<div class=bar></div><main>
<div class=card><div class=row><b>Your PCs</b> <span class=muted id=info></span>
<span style="flex:1"></span><div class=row style="flex:1 1 260px;justify-content:flex-end">
<input id=newname placeholder="New PC name" style="flex:1 1 140px">
<button onclick=addpc()>➕ Add PC</button></div></div><div id=tok class=muted></div>
<label class=muted style="display:flex;gap:6px;align-items:center;margin-top:8px"><input type=checkbox id=strict onchange="setStrict(this.checked)">
🔐 Only signed KeyPresser apps can connect (needs KeyPresser 2.0.85 or newer on every PC)</label></div>
<div id=list class="grid pcs"></div></main>
<script>
async function load(){
 let r=await fetch('/ui/pcs'); if(r.status==401){location='/login';return}
 let pcs=await r.json(); let h='';
 for(const p of pcs){
  h+=`<div class="card pc" onclick="location='/pc/${encodeURIComponent(p.name)}'">
  <h3><span class="dot ${p.online?p.state:'offline'}"></span>${p.name}
  ${p.live?'<span style="color:#e11d48">⚡ LIVE</span>':''}
  ${p.auth=='signed'?'<span title="Signed connection" style="font-size:13px">🔐</span>':p.auth=='token'?'<span title="Old KeyPresser - sends its token. Update it." style="font-size:12px;color:#b45309">⚠ old app</span>':''}
  ${p.guests?`<span title="Active guest links" style="font-size:13px">🔗${p.guests}</span>`:''}</h3>
  <div>${p.online?p.state:'offline'} · ${p.project||''} ${p.sequence?'· '+p.sequence:''}</div>
  <div class=muted>${p.step||''}</div>
  <div class=muted>${p.error?'⚠ '+p.error:''}</div>
  <div class=muted>${p.age==null?'never connected':'seen '+Math.round(p.age)+' s ago'}</div>
  <button style="float:right;margin-top:-30px;padding:6px 10px;background:#ffe4e6;color:#be123c"
   onclick="event.stopPropagation();delPc(${JSON.stringify(p.name).replace(/"/g,'&quot;')})" title="Delete this PC">🗑</button></div>`}
 document.getElementById('list').innerHTML=h||'<div class=card>No PCs yet - add one above.</div>';
 document.getElementById('info').textContent=pcs.filter(p=>p.online).length+' online of '+pcs.length;
}
async function delPc(name){
 const code=prompt('Delete the PC "'+name+'"?\\n\\nIts token stops working at once - that PC can not connect any more '+
  '(you can add it again later with a new token).\\n\\nType the delete code:');
 if(code==null)return;
 const r=await fetch('/ui/pc/'+encodeURIComponent(name),{method:'DELETE',
  headers:{'Content-Type':'application/json'},body:JSON.stringify({code:code})});
 const d=await r.json().catch(()=>({}));
 if(d.ok){alert('🗑 '+name+' is deleted');if(location.pathname!='/')location='/';else load()}
 else alert('✖ '+(d.error||'not deleted'))}
async function setStrict(on){if(on&&!confirm('Only signed apps can connect.\\nPCs with an older KeyPresser (⚠ old app) will be cut off until you update them. Turn it on?')){document.getElementById('strict').checked=false;return}
 await fetch('/ui/settings',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({strict:on})})}
fetch('/ui/settings').then(r=>r.json()).then(d=>{document.getElementById('strict').checked=!!d.strict}).catch(()=>{});
async function addpc(){
 let n=document.getElementById('newname').value.trim(); if(!n)return;
 let r=await fetch('/ui/pcs',{method:'POST',headers:{'Content-Type':'application/json'},
  body:JSON.stringify({name:n})}); let d=await r.json();
 document.getElementById('tok').innerHTML=d.token?
  `✔ <b>${d.name}</b> token (paste in KeyPresser → ☁ Connect): <input value="${d.token}"
  style="width:100%" onclick="this.select()">`:('✖ '+d.error); load();
}
load(); setInterval(load,3000);
let SV={};
async function srvInfo(check){try{const r=await fetch('/ui/server'+(check?'?check=1':''),{cache:'no-store'});SV=await r.json()}catch(e){return}
 document.getElementById('srv').textContent='server '+(SV.build?'build '+SV.build:'(old)')+(SV.update?' · new: '+SV.newest:'');
 document.getElementById('srv').onclick=()=>srvInfo(true);document.getElementById('srv').style.cursor='pointer';
 document.getElementById('srv').title='Tap to check for a new server now';
 document.getElementById('srvup').style.display=SV.update?'':'none'}
async function srvUpdate(){
 if(!confirm('Update the server to the newest version?\\n'+(SV.notes||'')+'\\n\\nIt restarts (PCs reconnect by themselves in a few seconds).'))return;
 const b=document.getElementById('srvup');b.disabled=true;b.textContent='⏳ Updating…';
 let d={};try{d=await (await fetch('/ui/server/update',{method:'POST'})).json()}catch(e){d={ok:false,msg:'no answer'}}
 if(!d.ok){alert('✖ '+(d.msg||'failed'));b.disabled=false;b.textContent='⬆ Update server';return}
 b.textContent='♻ Restarting…';
 const was=SV.code; await new Promise(r=>setTimeout(r,2500));
 for(let i=0;i<40;i++){await new Promise(r=>setTimeout(r,1500));
  try{const r=await fetch('/ui/server?check=1',{cache:'no-store'});if(r.ok){const v=await r.json();if(v.code!==was){SV=v;break}}}catch(e){}}
 b.disabled=false;b.textContent='⬆ Update server';srvInfo();
 alert(SV.update?'Still old - try again or update by hand':'✔ Server updated to build '+SV.build)}
srvInfo(); setInterval(srvInfo,600000);
</script></body></html>"""

PC_HTML = """<!doctype html><html><head><meta name=viewport
content="width=device-width,initial-scale=1"><title>{{name}} - KeyPresser</title>
<style>""" + BASE_CSS + """
.two{grid-template-columns:minmax(0,2fr) minmax(0,1fr)}
@media(max-width:800px){.two{grid-template-columns:minmax(0,1fr)}}
.shothead{display:flex;flex-wrap:wrap;align-items:center;gap:6px}
@media(max-width:640px){.shothead select{flex:1 1 100%;order:5}
#livebtn{padding:8px 10px}header b{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}}
#screen{width:100%;border-radius:10px;background:#0f172a;min-height:120px;display:block}
#screen.click{cursor:crosshair}.keys button{margin:3px;padding:8px 11px}
.btns button{margin:3px}#log{font-family:Consolas,monospace;font-size:12px;
white-space:pre-wrap;max-height:260px;overflow:auto;background:#0f172a;color:#cbd5e1;
padding:8px;border-radius:10px}table{width:100%;font-size:14px}
td{padding:3px 6px;border-bottom:1px solid #eef2ff}
.live{background:#e11d48!important;color:#fff!important}
#fs{position:fixed;inset:0;background:#000;z-index:50;display:none;
flex-direction:column}#fs.on{display:flex}
#fsbar{display:flex;flex-wrap:wrap;gap:4px;align-items:center;padding:4px 6px;
background:#0f172aee;color:#e2e8f0;font-size:13px;transition:opacity .3s}
#fsbar i{font-style:normal}#fsbar button{padding:6px 10px;border-radius:8px;border:0;background:#334155;
color:#fff;font-size:13px;cursor:pointer}#fsbar button.on{background:#16a34a}
#fsbar .kb{background:#475569}#fswrap{flex:1;display:flex;align-items:center;
justify-content:center;overflow:hidden;position:relative;touch-action:none}
#fs #screen{max-width:100%!important;max-height:100%!important;width:auto!important;margin:0!important;border-radius:0;
object-fit:contain;min-height:0}#fs #screen.click{cursor:default}
#fskeys{display:none;flex-wrap:wrap;gap:4px;padding:4px 6px;background:#0f172aee}
#fskeys.on{display:flex}#fskeys button{padding:9px 12px;border-radius:8px;border:0;
background:#334155;color:#fff;font-size:14px}#fskeys button.m.on{background:#2563eb}
@media(max-width:700px){ #fsbar{flex-wrap:nowrap;overflow-x:auto;scrollbar-width:none}
#fsbar::-webkit-scrollbar,#fskeys::-webkit-scrollbar{display:none}
#fsbar .lbl,#fsname,#fsbar>span[style]{display:none}#fsbar button{padding:8px 10px;
font-size:15px;flex:0 0 auto}#fsinfo{display:inline!important;flex:0 0 auto;font-size:12px}
#fskeys{flex-wrap:nowrap;overflow-x:auto}#fskeys button{flex:0 0 auto}}
#fsin{position:absolute;opacity:0;left:0;top:0;width:1px;height:1px;border:0}
#fsmsg{position:absolute;left:50%;top:12px;transform:translateX(-50%);
background:#000c;color:#fff;padding:6px 12px;border-radius:8px;font-size:13px;
pointer-events:none;display:none}#ring{position:absolute;width:26px;height:26px;
border:3px solid #22c55e;border-radius:50%;pointer-events:none;display:none;
transform:translate(-50%,-50%)}
</style><script src="/ui/runpop.js"></script></head><body>
<header><a href=/>⬅</a><b>{{name}}</b><span id=badge></span><span style="flex:1"></span>
<a href="/pc/{{name|urlencode}}/files" style="background:#ffffff1f;padding:8px 11px;border-radius:10px">📝 Files</a>
{% if cloud %}<a href="/serverpc/view/{{name|urlencode}}" target=_blank style="background:#22c55e;color:#fff;padding:8px 11px;border-radius:10px">🖥 Live browser</a>{% endif %}
{% if phone %}<a href="/cam/{{name|urlencode}}" target=_blank title="Live camera + sound from this phone (nothing is recorded)" style="background:#ffffff26;color:#fff;padding:8px 11px;border-radius:10px">📷 Camera</a>{% endif %}
<button id=livebtn onclick=toggleLive()>⚡ Live</button></header><div class=bar></div>
<main><div class="grid two">
<div>
 <div class=card><div id=head style="font-size:18px;font-weight:600"></div>
  <div id=step class=muted></div><div id=read class=muted></div>
  <div id=schedbox class=schedbox style="display:none"><b id=schedt>⏰</b><span id=scheds class=muted style="flex:1"></span>
   <button onclick="cmd('cancel_later')">✖ Cancel timer</button></div>
  <div id=aibox class=aibox style="display:none"><div class=row style="gap:8px;align-items:center">
   <b id=aihd>🤖 Last AI reply</b><span id=aiwhen class=muted style="flex:1"></span>
   <button onclick="aiCopy(this)">⧉ Copy</button><button onclick="aiMail()">✉ The mail it answered</button></div>
   <pre id=aitext></pre></div>
  <div id=err style="color:#e11d48"></div></div>
 <div class=card><div class=shothead>
  <b>📺 Screen</b><span id=shotinfo class=muted></span><span style="flex:1"></span>
  <select id=every onchange="shotCmd(this.value)">
   <option value=s0.0334>🧩 Smart 30/s - only changes (less internet)</option>
   <option value=s0.0667>🧩 Smart 15/s - only changes</option><option value=s0.1>🧩 Smart 10/s - only changes</option>
   <option value=0.0334>🎬 30 per second (max)</option><option value=0.0667>15 per second</option>
   <option value=0.1>10 per second</option>
   <option value=0.25>⚡ 4 per second</option><option value=0.5>2 per second</option>
   <option value=1 selected>every 1 s</option><option value=2>every 2 s</option>
   <option value=5>every 5 s</option><option value=0>only when it changes</option></select>
  <button onclick="hdNow()" title="One sharp, full-size picture">📸 Now</button>
  <select id=viewsel onchange="viewSet(this.value)" title="How big the screen picture shows here">
   <option value=fit>🔍 Fit window</option><option value=phone>📱 Phone size</option><option value=s>Small</option>
   <option value=m>Medium</option><option value=full>Full width</option></select>
  {% if not phone %}<button id=fastbtn onclick="fastToggle()" title="Fast live screen: smooth video straight from the PC (nothing is recorded)">🚀 Fast</button>
  <select id=fastq onchange="if(FV.sid)fvSend({type:'ctl',q:this.value})" title="Fast video quality"><option value=low>Low</option><option value=mid selected>Normal</option><option value=high>Sharp</option></select>{% endif %}
  <button id=gridbtn onclick="gridToggle()" title="Lines over the screen to see where things are">▦ Grid</button>
  <select id=gridsel onchange="gridSet(this.value)" title="Grid size"><option value=5>5×5</option><option value=10 selected>10×10</option>
   <option value=20>20×20</option><option value=c>✏ other…</option></select>
  <button class=main onclick="fsOpen()">⛶ Full screen</button></div><br>
  <img id=screen alt="No picture yet - turn on ⚡ Live or tap 📸 Now">
  <div id=hdbar style="display:none;margin-top:6px;background:#eef2ff;border-radius:10px;padding:6px 10px;font-size:13px" class=row>
   <b>📸 HD</b><span id=hdtxt class=muted></span><span style="flex:1"></span>
   <button onclick="hdFull()">🔍 100%</button><a id=hddl2 style="background:#16a34a;color:#fff;padding:7px 12px;border-radius:10px;text-decoration:none">⬇ Download</a>
   <button id=hdback onclick="hdBack()">▶ Back to live</button></div>
  <div class=muted id=clickinfo></div></div>
 <div class=card><div class=row><b>📷 Step pictures</b><span class=muted id=spinfo></span><span style="flex:1"></span>
   <select id=spmode onchange="spSet(this.value)" style="padding:6px;border-radius:8px">
    <option value=off>Off</option><option value=fail>When a step fails</option><option value=every>After every step</option></select>
   <button onclick="spClear()" title="Delete all step pictures">🗑</button></div>
  <div class=muted style="margin-top:4px">KeyPresser sends a small picture of the screen with the step name - see what happened even when you were not watching.</div>
  <div id=spgrid style="display:grid;grid-template-columns:repeat(auto-fill,minmax(160px,1fr));gap:8px;margin-top:8px;max-height:520px;overflow:auto"></div></div>
 <div class=card><b>⌨ Remote keyboard</b> <span id=kbinfo class=muted></span>
  <div class="keys phoneonly" style="display:none">
   <button onclick="key('Back')">◀ Back</button><button onclick="key('Home')">● Home</button>
   <button onclick="key('Recent apps')">▦ Recent</button><button onclick="key('enter')">Enter</button>
   <button onclick="key('backspace')">⌫</button><button onclick="key('up')">⬆ Scroll up</button>
   <button onclick="key('down')">⬇ Scroll down</button><button onclick="key('Notifications')">🔔</button>
  </div>
  <div class="keys phoneonly" style="display:none">
   <button onclick="swipe('up')" title="Finger moves up - the page goes down / next">👆 Swipe up</button>
   <button onclick="swipe('down')" title="Finger moves down - page back up / pull to refresh">👇 Swipe down</button>
   <button onclick="swipe('left')" title="Finger moves left - next photo / tab">👈 Swipe left</button>
   <button onclick="swipe('right')" title="Finger moves right - back / previous">👉 Swipe right</button>
   <span class=muted style="align-self:center">or drag on the ⛶ live picture</span>
  </div>
  <div class="keys phoneonly" style="display:none">
   <button onclick="airplane()" title="Airplane mode on for some seconds, then off again - the phone does it alone">✈ Airplane mode…</button>
   <button onclick="cmd('wake')" title="Turn the phone screen on">☀ Wake screen</button>
  </div>
  <div class="keys pconly">
   <button onclick="key('enter')">Enter</button><button onclick="key('tab')">Tab</button>
   <button onclick="key('esc')">Esc</button><button onclick="key('backspace')">⌫</button>
   <button onclick="key('up')">↑</button><button onclick="key('down')">↓</button>
   <button onclick="key('left')">←</button><button onclick="key('right')">→</button>
   <button onclick="key('space')">Space</button><button onclick="key('j')">j</button>
   <button onclick="key('k')">k</button><button onclick="key('ctrl+enter')">Ctrl+Enter</button>
   <button onclick="key('alt+left')">Alt+←</button><button onclick="key('f5')">F5</button>
  </div><div style="display:flex;gap:6px;margin-top:6px">
  <input id=combo placeholder="any key: ctrl+shift+t, shift+j, F5" style="flex:1">
  <button onclick="key(document.getElementById('combo').value)">Press</button></div>
  <div style="display:flex;gap:6px;margin-top:6px">
  <input id=txt placeholder="type text on the PC" style="flex:1">
  <button onclick="typeText()">Type</button></div></div>
</div>
<div>
 <div class=card><b>App control</b><div class=btns>
  <button class=go onclick="cmd('start')">▶ Start</button>
  <button class=stop onclick="cmd('stop')">⏹ Stop</button>
  <button onclick="cmd('pause')">⏸ Pause</button><button onclick="cmd('resume')">⏯ Resume</button>
  <button onclick="cmd('restart_project')">🔁 Restart project</button>
  <button onclick="cmd('skip_step')">⏭ Skip step</button>
  <button onclick="cmd('next_loop')">🔄 Next loop</button>
  <button onclick="gotoStep()">↩ Go to step…</button>
  <button onclick="runStep()" title="Run one step or a whole group once, as a test">▶ Run a step…</button>
  <button onclick="later()" title="Start the open sequence later - a countdown shows on the PC">⏰ Start later…</button>
  <button onclick="lastRun(NAME)" title="What the last ▶ Run did, read and set">📋 Last run result</button>
  <button class=pconly onclick="if(confirm('Restart KeyPresser on this PC?'))cmd('restart_app')">♻ Restart app</button>
  <button onclick="guestDlg()">🔗 Guest link</button>
  <button style="background:#ffe4e6;color:#be123c" onclick="delPc(NAME)">🗑 Delete PC</button>
  <button id=updb class=pconly onclick="if(confirm('Update KeyPresser on this PC to the newest version? It closes and opens again.'))cmd('update_app')">⬆ Update app</button>
  </div><div style="display:flex;gap:6px;margin-top:8px">
  <select id=proj style="flex:1"></select>
  <button class=main onclick="cmd('open_project',{name:document.getElementById('proj').value})">📁 Open & start</button></div>
  <div style="display:flex;gap:6px;margin-top:8px">
  <input id=vname placeholder="variable" style="width:40%"><input id=vval placeholder="value" style="flex:1">
  <button onclick="cmd('set_var',{name:vname.value,value:vval.value})">🧮 Set</button></div>
  <div id=ack class=muted style="margin-top:6px"></div></div>
 <div class=card><b>🏷 Variables</b><table id=vars></table>
  <div id=counts class=muted></div></div>
 <div class=card><b>Log</b><div id=log></div></div>
</div></div></main>
<div id=gbg style="display:none;position:fixed;inset:0;background:#0008;z-index:70;align-items:center;justify-content:center;padding:10px">
 <div class=card style="max-width:520px;width:100%;max-height:90vh;overflow:auto">
  <h3 style="margin-top:0">🔗 Guest link - view only</h3>
  <div class=muted>Anyone with the link can WATCH this PC's screen (no keyboard, no mouse, no files).
   It stops working by itself.</div>
  <div class=row style="margin:12px 0">
   <select id=gmin style="padding:8px"><option value=10 selected>10 minutes</option><option value=30>30 minutes</option>
    <option value=60>1 hour</option><option value=180>3 hours</option><option value=1440>1 day</option><option value=10080>7 days</option></select>
   <input id=gmin2 type=number min=1 placeholder="or minutes" style="width:110px;padding:8px">
   <input id=glabel placeholder="note (who is it for?)" style="flex:1;padding:8px">
   <button class=main onclick="guestNew()">➕ Make link</button></div>
  <div id=gnew></div>
  <b>Active links</b><div id=glist class=muted style="margin-top:6px">…</div>
  <div style="text-align:right;margin-top:12px"><button onclick="document.getElementById('gbg').style.display='none'">Close</button></div>
 </div></div>
<div id=hdbg style="display:none;position:fixed;inset:0;background:#000e;z-index:80;flex-direction:column">
 <div style="display:flex;gap:6px;align-items:center;padding:8px 10px;background:#0f172a;color:#e2e8f0;flex-wrap:wrap">
  <b>📸 HD picture</b><span id=hdinfo style="opacity:.8;font-size:13px"></span><span style="flex:1"></span>
  <button onclick="hdZoom()" id=hdz>🔍 100%</button><button onclick="hdShot()">⟳ New</button>
  <a id=hddl style="background:#16a34a;color:#fff;padding:7px 12px;border-radius:10px;text-decoration:none">⬇ Download</a>
  <a id=hdopen target=_blank style="background:#334155;color:#fff;padding:7px 12px;border-radius:10px;text-decoration:none">↗ Open</a>
  <button onclick="document.getElementById('hdbg').style.display='none'">✕</button></div>
 <div id=hdwrap style="flex:1;overflow:auto;display:flex;align-items:center;justify-content:center">
  <img id=hdimg style="max-width:100%;max-height:100%;cursor:zoom-in" onclick="hdZoom()"></div></div>
<div id=fs><div id=fsbar>
 <b id=fsname></b><span id=fsinfo style="opacity:.8"></span><span style="flex:1"></span>
 <button id=fskb onclick="fsKb()">⌨ <span class=lbl>Keyboard: </span><i>OFF</i></button>
 <button id=fsmouse onclick="fsMouse()">🖱 <span class=lbl>Mouse: </span><i>OFF</i></button>
 <button onclick="fsKeysBar()">🔣<span class=lbl> Keys</span></button>
 <button id=fsgrid onclick="gridToggle()">▦<span class=lbl> Grid</span></button>
 {% if not phone %}<button id=fsfast onclick="fastToggle()">🚀<span class=lbl> Fast</span></button>{% endif %}
 <button onclick="fsPhoneKb()" title="Phone / tablet keyboard">📱<span class=lbl> Type</span></button>
 <select id=fsevery onchange="every_set(this.value)" style="padding:5px;border-radius:8px;min-width:74px;flex:0 0 auto">
  <option value=s0.0334>🧩 30/s</option><option value=s0.0667>🧩 15/s</option><option value=s0.1>🧩 10/s</option>
  <option value=0.0334>30/s</option><option value=0.0667>15/s</option>
  <option value=0.1>10/s</option><option value=0.25>4/s</option><option value=1>1/s</option></select>
 <button onclick="hdNow()" title="One sharp, full-size picture">📸<span class=lbl> Now</span></button>
 <button onclick="fsClose()">✕<span class=lbl> Exit</span></button></div>
 <div id=fskeys>
  <button class=m data-m=ctrl onclick="mod(this)">Ctrl</button><button class=m data-m=shift onclick="mod(this)">Shift</button>
  <button class=m data-m=alt onclick="mod(this)">Alt</button><button class=m data-m=win onclick="mod(this)">Win</button>
  <button onclick="vk('esc')">Esc</button><button onclick="vk('tab')">Tab</button><button onclick="vk('enter')">Enter</button>
  <button onclick="vk('backspace')">⌫</button><button onclick="vk('delete')">Del</button>
  <button onclick="vk('up')">↑</button><button onclick="vk('down')">↓</button><button onclick="vk('left')">←</button>
  <button onclick="vk('right')">→</button><button onclick="vk('home')">Home</button><button onclick="vk('end')">End</button>
  <button onclick="vk('pageup')">PgUp</button><button onclick="vk('pagedown')">PgDn</button>
  <button onclick="vk('f5')">F5</button><button onclick="vk('alt+tab')">Alt+Tab</button><button onclick="vk('ctrl+c')">Ctrl+C</button>
  <button onclick="vk('ctrl+v')">Ctrl+V</button><button onclick="vk('ctrl+a')">Ctrl+A</button><button onclick="vk('ctrl+z')">Ctrl+Z</button>
  <button onclick="vk('win+d')">Win+D</button><button onclick="fsRight=!fsRight;this.classList.toggle('on',fsRight)">Right-click next tap</button>
 </div>
 <div id=fswrap><div id=fsmsg></div><div id=ring></div><input id=fsin autocomplete=off autocapitalize=off spellcheck=false></div>
</div>
<script>
const NAME={{name|tojson}}; const B='/ui/pc/'+encodeURIComponent(NAME);
let live=false, S={}, lastShot=0;
async function api(p,opt){let r=await fetch(B+p,opt); if(r.status==401){location='/login';throw 0} return r.json()}
async function cmd(c,args){
 let d=await api('/cmd',{method:'POST',headers:{'Content-Type':'application/json'},
  body:JSON.stringify(Object.assign({cmd:c},args||{}))});
 const a=document.getElementById('ack'); a.textContent='⏳ '+c+' sent…';
 for(let i=0;i<40;i++){await new Promise(r=>setTimeout(r,500));
  let k=await api('/ack/'+d.id); if(k.id){a.textContent=(k.ok?'✔ ':'✖ ')+c+' '+(k.msg||'');
   if(c=='run_step'&&k.ok&&window.runWatch)runWatch(NAME,d.id,(k.msg||'').replace(/^▶ running once: /,''));return k}}
 a.textContent='… '+c+' waiting for the PC (it checks every 15 s, faster in ⚡ Live)';
}
function key(k){if(k)cmd('key',{key:k})}
function aiCopy(b){const A=window._ai;if(!A)return;navigator.clipboard.writeText(A.text||'').then(()=>{b.textContent='✔ Copied';setTimeout(()=>b.textContent='⧉ Copy',1200)})}
function aiMail(){const A=window._ai;alert(A&&A.mail?'The text the AI read:\\n\\n'+A.mail:'(no mail text was kept)')}
function typeText(){let t=document.getElementById('txt'); if(t.value){cmd('type',{text:t.value}); t.value=''}}
function gotoStep(){let n=prompt('Go to step number:'); if(n)cmd('goto_step',{n:+n})}
function later(){let v=prompt('Start the open sequence later.\\nMinutes (like 45), hours (like 2h) or a time (like 14:30):','60');
 if(!v)return;v=v.trim().toLowerCase();let a;
 if(/^\\d{1,2}[:.]\\d{2}\\s*(am|pm)?$/.test(v))a={at:v};else if(/h/.test(v))a={hours:parseFloat(v)};else a={minutes:parseFloat(v)};
 if(!a.at&&!(a.hours>0||a.minutes>0))return alert('Write minutes like 45, hours like 2h, or a time like 14:30');
 a.awake=confirm('☕ Keep the PC awake until then (no sleep, screen stays on)?\\n\\nOK = yes · Cancel = no');cmd('start_later',a)}
function runStep(){let n=prompt('Run which step once? (in the open sequence)\\nA number like 3 - or 3.2 for sub-step 2 of group 3. A group runs all its sub-steps.');
 if(!n)return;const p=String(n).trim().split('.').map(x=>parseInt(x,10));
 if(p.some(x=>!(x>0)))return alert('Write a step number like 3 or 3.2');cmd('run_step',{path:p,one_based:true})}
async function toggleLive(){live=!live; await api('/live',{method:'POST',
 headers:{'Content-Type':'application/json'},body:JSON.stringify({on:live})});
 if(live){shotCmd(document.getElementById('every').value);screenLoop()} paint()}
function paint(){document.getElementById('livebtn').className=live?'live':'';
 document.getElementById('livebtn').textContent=live?'⚡ LIVE (tap to stop)':'⚡ Live'}
const img=document.getElementById('screen');
img.addEventListener('click',e=>{ if(fsOn||!S.keys_allowed)return;
 const r=img.getBoundingClientRect(); const fx=(e.clientX-r.left)/r.width, fy=(e.clientY-r.top)/r.height;
 if(confirm('Click on the PC here?'))cmd('click',{fx:fx,fy:fy})});
let cfgDone=false;
async function tick(){
 try{ S=await api('/state'+(live&&!document.hidden?'?live=1':''));}catch(e){return}
 if(!cfgDone&&S.shot_cfg){cfgDone=true;const c=S.shot_cfg,v=(c.smart?'s':'')+c.every,sel=document.getElementById('every');
  for(const o of sel.options)if(Math.abs(parseFloat(o.value.replace('s',''))-c.every)<0.001&&o.value.startsWith('s')==!!c.smart)sel.value=o.value}
 if(S.android!==window._andr){window._andr=S.android;
  document.querySelectorAll('.pconly').forEach(e=>e.style.display=S.android?'none':'');
  document.querySelectorAll('.phoneonly').forEach(e=>e.style.display=S.android?'':'none');
  document.getElementById('combo').parentNode.style.display=S.android?'none':'flex'}
 const st=S.online?S.state:'offline';
 document.getElementById('badge').innerHTML=`<span class="dot ${st}"></span>${st}`;
 document.getElementById('head').textContent=(S.project||'-')+(S.sequence?'  ·  '+S.sequence:'')+(S.loop?'  ·  loop '+S.loop:'');
 document.getElementById('step').textContent=S.step||S.status||'';
 document.getElementById('read').textContent=S.read?'Last read: '+S.read:'';
 {const sc=S.sched,sb=document.getElementById('schedbox');
  if(sc&&S.online&&S.state=='stopped'){sb.style.display='';const l=Math.max(0,Math.round(sc.at-Date.now()/1000));
   const h=Math.floor(l/3600),m=Math.floor(l%3600/60);
   document.getElementById('schedt').textContent='⏰ Starts in '+(h?h+' h '+m+' min':m+' min '+(l%60)+' s');
   document.getElementById('scheds').textContent='at '+sc.at_text+' (PC time)'+(sc.awake?' · ☕ PC kept awake':'')}
  else sb.style.display='none'}
 const A=S.ai,ab=document.getElementById('aibox');window._ai=A;
 if(A&&(A.text||A.err)){ab.style.display='';ab.className='aibox'+(A.ok?'':' bad');
  document.getElementById('aihd').textContent=A.ok?(A.how=='Gemini'?'🤖 AI reply':'💬 Ready reply')+' → {'+(A.var||'reply')+'}':'✖ AI reply failed';
  const ago=A.time?Math.max(0,Math.round(Date.now()/1000-A.time)):0;
  document.getElementById('aiwhen').textContent=(A.how?A.how+' · ':'')+(ago<60?ago+' s ago':ago<3600?Math.round(ago/60)+' min ago':new Date(A.time*1000).toLocaleString());
  const t=document.getElementById('aitext'),v=A.ok?A.text:A.err;if(t.textContent!==v)t.textContent=v}
 else ab.style.display='none';
 document.getElementById('err').textContent=S.error?'⚠ '+S.error:'';
 document.getElementById('kbinfo').textContent=S.keys_allowed?'':'(turned off on this PC: KeyPresser → ☁ Connect → Allow remote keyboard)';
 img.className=S.keys_allowed?'click':'';
 document.getElementById('clickinfo').textContent=S.keys_allowed?'Tap the picture to click there.':'';
 let v='';for(const k in (S.vars||{}))v+=`<tr><td><b>${k}</b></td><td>${String(S.vars[k]).slice(0,120)}</td></tr>`;
 document.getElementById('vars').innerHTML=v||'<tr><td class=muted>none</td></tr>';
 const c=S.counts||{};document.getElementById('counts').textContent=Object.keys(c).map(k=>k+': '+c[k]).join('  ·  ');
 document.getElementById('log').textContent=(S.log||[]).join('\\n');
 const sel=document.getElementById('proj'); const cur=sel.value;
 if(sel.options.length!=(S.projects||[]).length){sel.innerHTML=(S.projects||[]).map(p=>`<option>${p}</option>`).join(''); if(cur)sel.value=cur}
 if(S.live&&!live){live=true;paint()} if(!S.live&&live&&S.online){}
 if(!spCfg&&S.steppics){spCfg=true;document.getElementById('spmode').value=S.steppics}
 if(!live&&!hdOn()&&S.shot_time&&S.shot_time!=lastShot){lastShot=S.shot_time; img.src=B+'/shot.jpg?t='+lastShot;}
 const age=S.shot_time?Math.max(0,Date.now()/1000-S.shot_time):null;
 document.getElementById('shotinfo').textContent=age==null?'':(live?`${(streaming?S.fps:fps).toFixed(1)} ${isSmart()?'updates':'pictures'}/s · ${S.kbs||0} KB/s · `:'')+(age<1.5||(live&&isSmart())?'live':'picture '+Math.round(age)+' s old');
}
let fps=0, frames=[], looping=false, streaming=false;
function every(){return parseFloat(String(document.getElementById('every').value).replace('s',''))}
function isSmart(){return String(document.getElementById('every').value).startsWith('s')}
function shotCmd(v){v=String(v);return cmd('shot',{every:parseFloat(v.replace('s','')),smart:v.startsWith('s')})}
// ---- 🧩 smart live: full picture once, then only the squares that changed
const SM={after:0,cv:null,ctx:null,busy:false,again:false,url:null,old:null};
async function smartStep(){
 const r=await fetch(B+'/smart?after='+SM.after,{cache:'no-store'});
 if(r.status==401){location='/login';return}
 if(!r.ok){await new Promise(x=>setTimeout(x,800));return}
 const buf=await r.arrayBuffer(); if(buf.byteLength<4)return;
 const hl=new DataView(buf).getUint32(0); const hd=JSON.parse(new TextDecoder().decode(new Uint8Array(buf,4,hl)));
 let off=4+hl, drew=false;
 for(const f of hd.frames){const part=new Uint8Array(buf,off,f.len);off+=f.len;
  if(f.kind!='key'&&!SM.ctx){SM.after=f.sid;continue}
  let bm;try{bm=await createImageBitmap(new Blob([part],{type:'image/jpeg'}))}catch(e){continue}
  if(f.kind=='key'){const [W,H]=String(f.size).split('x').map(Number);
   if(!SM.cv)SM.cv=document.createElement('canvas');
   if(SM.cv.width!=(W||bm.width)||SM.cv.height!=(H||bm.height)){SM.cv.width=W||bm.width;SM.cv.height=H||bm.height}
   SM.ctx=SM.cv.getContext('2d');SM.ctx.drawImage(bm,0,0)}
  else{const T=f.tile,per=f.per||16;f.tiles.forEach(([c,rw],k)=>SM.ctx.drawImage(bm,(k%per)*T,Math.floor(k/per)*T,T,T,c*T,rw*T,T,T))}
  if(bm.close)bm.close();SM.after=f.sid;drew=true}
 if(drew){smartShow();const now=Date.now();frames.push(now);frames=frames.filter(x=>now-x<3000);fps=frames.length/3;lastShot=Date.now()/1000}}
function smartShow(){if(!SM.cv)return;if(SM.busy){SM.again=true;return}SM.busy=true;
 SM.cv.toBlob(b=>{SM.busy=false;if(b&&!hdOn()){if(SM.old)URL.revokeObjectURL(SM.old);SM.old=SM.url;SM.url=URL.createObjectURL(b);img.src=SM.url}
  if(SM.again){SM.again=false;smartShow()}},'image/jpeg',0.93)}
function useStream(){ // 10+ pictures per second: one MJPEG stream
 if(live&&!isSmart()&&every()>0&&every()<=0.1){ if(!streaming){streaming=true; img.src=B+'/stream.mjpg?t='+Date.now();} return true}
 if(streaming){streaming=false; img.removeAttribute('src')} return false}
async function screenLoop(){ if(looping)return; looping=true;
 while(live){ if(hdOn()){await new Promise(r=>setTimeout(r,300));continue}
  if(hdHold&&!hdOn()){hdHold=0;document.getElementById('hdbar').style.display='none'}
  if(useStream()){await new Promise(r=>setTimeout(r,500));continue}
  if(isSmart()){try{await smartStep()}catch(e){await new Promise(r=>setTimeout(r,1000))}continue}
  try{
   const r=await fetch(B+'/shot.jpg?after='+(lastShot||0.001),{cache:'no-store'});
   if(r.status==401){location='/login';break}
   if(r.ok){const t=+r.headers.get('X-Shot-Time')||0;
     if(t>lastShot){lastShot=t; const u=URL.createObjectURL(await r.blob());
       const pre=new Image(); pre.onload=()=>{const old=img.src;img.src=u;if(old.startsWith('blob:'))URL.revokeObjectURL(old)}; pre.src=u;
       const now=Date.now(); frames.push(now); frames=frames.filter(x=>now-x<3000); fps=frames.length/3;}}
   else await new Promise(r=>setTimeout(r,800));
 }catch(e){await new Promise(r=>setTimeout(r,1000))} }
 looping=false;}
setInterval(()=>{if(live)screenLoop();else useStream()},500);
img.addEventListener('error',()=>{if(streaming){streaming=false;setTimeout(useStream,1000)}});
// ---------- ⛶ full screen live + remote keyboard / mouse
let fsOn=false, kbOn=false, mouseOn=false, fsRight=false, mods={}, tbuf='', tTimer=null, home=null;
const SWIPES={up:[.5,.75,.5,.3],down:[.5,.3,.5,.75],left:[.85,.5,.15,.5],right:[.15,.5,.85,.5]};
function airplane(){const v=prompt('✈ Airplane mode on for how many seconds?\\n\\nThe phone goes offline, then turns it off again by itself. A run that is going pauses and goes on when the internet is back.','20');
 const n=parseFloat(v);if(!(n>0))return;cmd('airplane',{secs:Math.min(600,n),resume:true})}
function swipe(d){const v=SWIPES[d];cmd('swipe',{fx:v[0],fy:v[1],fx2:v[2],fy2:v[3],ms:300})}
function send(c,args){ // fire-and-forget, keeps order on the PC
 return fetch(B+'/cmd',{method:'POST',headers:{'Content-Type':'application/json'},
  body:JSON.stringify(Object.assign({cmd:c},args||{}))}).catch(()=>{})}
function fsMsg(t,ms){const m=document.getElementById('fsmsg');m.textContent=t;m.style.display='block';
 clearTimeout(m._t);m._t=setTimeout(()=>m.style.display='none',ms||1500)}
function every_set(v){document.getElementById('every').value=v;shotCmd(v)}
async function fsOpen(){const fs=document.getElementById('fs');
 home=img.parentNode; document.getElementById('fswrap').prepend(img); fs.classList.add('on'); fsOn=true;
 document.getElementById('fsname').textContent=NAME+'  ';
 const e=document.getElementById('every'); if(every()>0.25||every()==0){e.value='0.1'}
 document.getElementById('fsevery').value=e.value;
 if(!live)await toggleLive(); else shotCmd(e.value);
 try{await fs.requestFullscreen({navigationUI:'hide'})}catch(_){}
 if(!S.keys_allowed)fsMsg('⌨ Remote keyboard is OFF on this PC - turn it on in KeyPresser → ☁ Connect → Allow remote keyboard',5000);
 else fsMsg('Turn on ⌨ Keyboard or 🖱 Mouse to control the PC',2500); fsPaint()}
function fsClose(){fsOn=false; if(kbOn)fsKb(); mouseOn=false; document.getElementById('fs').classList.remove('on');
 if(home)home.insertBefore(img,document.getElementById('clickinfo'));
 if(document.fullscreenElement)document.exitFullscreen().catch(()=>{}); fsPaint()}
document.addEventListener('fullscreenchange',()=>{if(!document.fullscreenElement&&fsOn&&!kbOn)fsClose()});
async function fsKb(){kbOn=!kbOn;
 if(kbOn&&!S.keys_allowed){kbOn=false;fsMsg('Remote keyboard is OFF on this PC (KeyPresser → ☁ Connect → Allow)',4000)}
 try{if(kbOn&&navigator.keyboard&&navigator.keyboard.lock)await navigator.keyboard.lock();
  else if(navigator.keyboard&&navigator.keyboard.unlock)navigator.keyboard.unlock()}catch(_){}
 if(kbOn)fsMsg('⌨ Your keys now go to the PC'+(navigator.keyboard&&navigator.keyboard.lock?' (hold Esc to leave full screen)':''),2500);
 fsPaint()}
function fsMouse(){mouseOn=!mouseOn;
 if(mouseOn&&!S.keys_allowed){mouseOn=false;fsMsg('Remote mouse is OFF on this PC (KeyPresser → ☁ Connect → Allow)',4000)}
 else if(mouseOn)fsMsg('🖱 Tap = click · double tap = double click · long press = right click · wheel / two fingers = scroll',3500);
 fsPaint()}
function fsKeysBar(){document.getElementById('fskeys').classList.toggle('on')}
function fsPhoneKb(){if(!S.keys_allowed){fsMsg('Remote keyboard is OFF on this PC',3000);return}
 const i=document.getElementById('fsin'); i.value=''; i.focus(); fsMsg('Type - letters go to the PC',2000)}
function fsPaint(){const b=document.getElementById('fskb');b.querySelector('i').textContent=kbOn?'ON':'OFF';b.classList.toggle('on',kbOn);
 const m=document.getElementById('fsmouse');m.querySelector('i').textContent=mouseOn?'ON':'OFF';m.classList.toggle('on',mouseOn);
 img.style.cursor=mouseOn?'crosshair':'default';
 document.getElementById('fswrap').style.touchAction=mouseOn?'none':'pinch-zoom'}
function mod(b){const k=b.dataset.m;mods[k]=!mods[k];b.classList.toggle('on',mods[k])}
function useMods(k){const pre=['ctrl','shift','alt','win'].filter(m=>mods[m]);
 if(pre.length){mods={};document.querySelectorAll('#fskeys .m').forEach(b=>b.classList.remove('on'))}
 return pre.concat([k]).join('+')}
function vk(k){flushType(); if(!S.keys_allowed){fsMsg('Remote keyboard is OFF on this PC',3000);return}
 send('key',{key:useMods(k)}); fsMsg('⌨ '+k,600)}
function flushType(){clearTimeout(tTimer); if(tbuf){send('type',{text:tbuf}); tbuf=''}}
function typeChar(ch){tbuf+=ch; clearTimeout(tTimer); tTimer=setTimeout(flushType,60)}
const KMAP={Enter:'enter',Tab:'tab',Escape:'esc',Backspace:'backspace',Delete:'delete',Insert:'insert',
 ArrowUp:'up',ArrowDown:'down',ArrowLeft:'left',ArrowRight:'right',Home:'home',End:'end',
 PageUp:'pageup',PageDown:'pagedown',CapsLock:'capslock',ContextMenu:'menu',PrintScreen:'printscreen'};
let escT=0;
document.addEventListener('keydown',e=>{
 if(!fsOn)return; if(e.target&&e.target.id=='fsin')return;
 if(!kbOn){if(e.key=='Escape')fsClose();return}
 e.preventDefault(); e.stopPropagation();
 if(e.key=='Escape'){if(!escT)escT=Date.now(); else if(Date.now()-escT>900){escT=0;fsClose();return}}
 if(['Control','Shift','Alt','Meta','OS'].includes(e.key))return;
 let k=KMAP[e.key]||(/^F\\d{1,2}$/.test(e.key)?e.key.toLowerCase():null);
 const anyMod=e.ctrlKey||e.altKey||e.metaKey;
 if(!k&&e.key==' '&&anyMod)k='space';
 if(!k&&e.key.length==1&&!anyMod){typeChar(e.key);return}
 if(!k&&e.key.length==1){k=(e.code&&/^Key[A-Z]$/.test(e.code))?e.code.slice(3).toLowerCase():
   (e.code&&/^Digit\\d$/.test(e.code))?e.code.slice(5):e.key.toLowerCase()}
 if(!k)return; flushType();
 const pre=[];if(e.ctrlKey)pre.push('ctrl');if(e.altKey)pre.push('alt');if(e.shiftKey&&(KMAP[e.key]||anyMod))pre.push('shift');if(e.metaKey)pre.push('win');
 send('key',{key:pre.concat([k]).join('+')})},true);
document.addEventListener('keyup',e=>{if(e.key=='Escape')escT=0},true);
const fsin=document.getElementById('fsin');
fsin.addEventListener('beforeinput',e=>{
 if(e.inputType=='deleteContentBackward'){e.preventDefault();flushType();send('key',{key:'backspace'})}
 else if(e.inputType=='insertLineBreak'||e.inputType=='insertParagraph'){e.preventDefault();flushType();send('key',{key:'enter'})}});
fsin.addEventListener('input',()=>{if(fsin.value){typeChar(fsin.value);fsin.value=''}});
fsin.addEventListener('keydown',e=>{if(e.key=='Enter'){e.preventDefault();flushType();send('key',{key:'enter'})}
 else if(e.key=='Backspace'&&!fsin.value){e.preventDefault();flushType();send('key',{key:'backspace'})}});
function pos(e){const r=img.getBoundingClientRect(); // object-fit: contain
 const nw=img.naturalWidth||r.width, nh=img.naturalHeight||r.height; const s=Math.min(r.width/nw,r.height/nh);
 const w=nw*s,h=nh*s,ox=r.left+(r.width-w)/2,oy=r.top+(r.height-h)/2;
 const fx=(e.clientX-ox)/w, fy=(e.clientY-oy)/h; if(fx<0||fy<0||fx>1||fy>1)return null;
 return {fx:+fx.toFixed(4),fy:+fy.toFixed(4)}}
function ring(e,color){const g=document.getElementById('ring'),w=document.getElementById('fswrap').getBoundingClientRect();
 g.style.left=(e.clientX-w.left)+'px';g.style.top=(e.clientY-w.top)+'px';g.style.borderColor=color||'#22c55e';
 g.style.display='block';clearTimeout(g._t);g._t=setTimeout(()=>g.style.display='none',400)}
let pd=null, lastTap=0, tapTimer=null, lpTimer=null;
img.addEventListener('pointerdown',e=>{if(!fsOn||!mouseOn)return; e.preventDefault();
 pd={x:e.clientX,y:e.clientY,t:Date.now(),e:e,moved:false,lp:false};
 lpTimer=setTimeout(()=>{if(pd&&!pd.moved){pd.lp=true;const p=pos(pd.e);if(p){ring(pd.e,'#f59e0b');send('click',Object.assign({button:'right'},p))}}},600)});
img.addEventListener('pointermove',e=>{if(!pd)return; const dy=e.clientY-pd.y;
 if(Math.abs(dy)>12||Math.abs(e.clientX-pd.x)>12){pd.moved=true;clearTimeout(lpTimer)}
 if(S.android)return;                       // phone: one swipe when the finger lifts
 if(e.pointerType=='touch'&&pd.moved&&Math.abs(dy)>30){const p=pos(pd.e)||{};
  send('scroll',Object.assign({dy:dy>0?3:-3},p));pd.y=e.clientY}});
img.addEventListener('pointerup',e=>{clearTimeout(lpTimer); if(!pd)return; const d=pd; pd=null;
 if(S.android&&d.moved&&!d.lp){const a=pos(d.e),b=pos(e);
  if(a&&b){ring(e,'#a855f7');send('swipe',{fx:a.fx,fy:a.fy,fx2:b.fx,fy2:b.fy,ms:Math.max(150,Math.min(1500,Date.now()-d.t))})}return}
 if(d.moved||d.lp)return; const p=pos(e); if(!p)return; flushType();
 if(fsRight){fsRight=false;document.querySelectorAll('#fskeys button.on:not(.m)').forEach(b=>b.classList.remove('on'));
  ring(e,'#f59e0b');send('click',Object.assign({button:'right'},p));return}
 const now=Date.now();
 if(now-lastTap<350){clearTimeout(tapTimer);lastTap=0;ring(e,'#2563eb');send('click',Object.assign({button:'double'},p));return}
 lastTap=now; ring(e); tapTimer=setTimeout(()=>send('click',Object.assign({button:'left'},p)),250)});
img.addEventListener('contextmenu',e=>{if(fsOn)e.preventDefault()});
document.getElementById('fswrap').addEventListener('wheel',e=>{if(!fsOn||!mouseOn)return;e.preventDefault();
 const p=pos(e)||{}; send('scroll',Object.assign({dy:e.deltaY>0?-3:3},p))},{passive:false});
setInterval(()=>{if(!fsOn)return; const age=S.shot_time?Math.max(0,Date.now()/1000-S.shot_time):null;
 document.getElementById('fsinfo').textContent=(S.online?'':'offline · ')+(live?(streaming?S.fps:fps).toFixed(1)+(isSmart()?' updates/s · ':' pictures/s · ')+(S.kbs||0)+' KB/s':'')+(age!=null&&age>3?' · picture '+Math.round(age)+' s old':'');
 const bar=document.getElementById('fsbar');},700);
async function delPc(name){
 const code=prompt('Delete the PC "'+name+'"?\\n\\nIts token stops working at once - that PC can not connect any more '+
  '(you can add it again later with a new token).\\n\\nType the delete code:');
 if(code==null)return;
 const r=await fetch('/ui/pc/'+encodeURIComponent(name),{method:'DELETE',
  headers:{'Content-Type':'application/json'},body:JSON.stringify({code:code})});
 const d=await r.json().catch(()=>({}));
 if(d.ok){alert('🗑 '+name+' is deleted');if(location.pathname!='/')location='/';else load()}
 else alert('✖ '+(d.error||'not deleted'))}

// ---------- 📸 Now = one sharp HD picture, shown in the screen box
let hdHold=0, hdUrl='';
function hdOn(){return hdHold>Date.now()}
async function hdNow(){const bar=document.getElementById('hdbar'),t=document.getElementById('hdtxt');
 bar.style.display='flex';t.textContent=' ⏳ asking the PC for a sharp picture…';
 const d=await api('/cmd',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({cmd:'shot',hd:true})});
 let k=null;for(let i=0;i<90;i++){await new Promise(r=>setTimeout(r,i<20?300:1000));k=await api('/ack/'+d.id);if(k.id)break;k=null}
 if(!k||!k.ok){t.textContent=' ✖ '+(k?k.msg:'the PC did not answer - is it online?');return}
 hdUrl=B+'/hd.jpg?t='+Date.now();
 hdHold=Date.now()+(live?20000:1e12); streaming=false;   // live waits 20 s
 await new Promise(res=>{const pre=new Image();pre.onload=pre.onerror=res;pre.src=hdUrl});
 img.src=hdUrl; document.getElementById('hddl2').href=B+'/hd.jpg?dl=1&t='+Date.now();
 t.textContent=' '+k.msg+' · '+new Date().toLocaleTimeString()+(live?' · live again in 20 s':'');
 document.getElementById('hdback').style.display=live?'':'none'}
function hdBack(){hdHold=0;streaming=false;document.getElementById('hdbar').style.display='none';
 if(!live&&S.shot_time){img.src=B+'/shot.jpg?t='+S.shot_time}}
function hdFull(){if(!hdUrl)return;const bg=document.getElementById('hdbg');bg.style.display='flex';
 const i=document.getElementById('hdimg');i.src=hdUrl;document.getElementById('hddl').href=B+'/hd.jpg?dl=1&t='+Date.now();
 document.getElementById('hdopen').href=hdUrl;document.getElementById('hdinfo').textContent=document.getElementById('hdtxt').textContent;
 if(!hdBig)hdZoom()}
// ---------- 📷 step pictures
let spLast=0, spPics=[];
async function spLoad(){let d;try{d=await api('/steppics?after='+spLast)}catch(e){return}
 if(d.pics&&d.pics.length){spPics=d.pics.concat(spPics).slice(0,150);spLast=Math.max(spLast,...d.pics.map(p=>p.id));spDraw()}}
function spDraw(){const g=document.getElementById('spgrid');
 g.innerHTML=spPics.map(p=>`<div onclick="spOpen(${p.id})" style="cursor:pointer;border:2px solid ${p.ok?'#e2e8f0':'#f43f5e'};border-radius:10px;overflow:hidden;background:#fff">
  <img loading=lazy src="${B}/steppic/${p.id}.jpg" style="width:100%;display:block;aspect-ratio:16/9;object-fit:cover;background:#0f172a">
  <div style="padding:4px 6px;font-size:11.5px;line-height:1.3"><b>${new Date(p.t*1000).toLocaleTimeString()}</b> ${(p.label||'').replace(/[<>&]/g,'')}</div></div>`).join('')
  ||'<div class=muted>No step pictures yet.</div>';
 document.getElementById('spinfo').textContent=spPics.length?' · '+spPics.length+' pictures':''}
function spOpen(id){const p=spPics.find(x=>x.id==id);if(!p)return;const bg=document.getElementById('hdbg');bg.style.display='flex';
 const u=B+'/steppic/'+id+'.jpg';document.getElementById('hdimg').src=u;document.getElementById('hdopen').href=u;
 document.getElementById('hddl').href=u+'?dl=1';document.getElementById('hdinfo').textContent=' '+new Date(p.t*1000).toLocaleString()+' · '+(p.label||'')}
async function spSet(m){const k=await cmd('steppics',{mode:m})}
async function spClear(){if(!confirm('Delete all step pictures of this PC?'))return;await fetch(B+'/steppics',{method:'DELETE'});spPics=[];spDraw()}
let spCfg=false;
setInterval(()=>{if(!document.hidden)spLoad()},4000);spLoad();
// ---------- 📸 HD viewer (zoom)
let hdBig=false;
async function hdShot(){const bg=document.getElementById('hdbg'),info=document.getElementById('hdinfo');
 if(document.fullscreenElement)document.exitFullscreen().catch(()=>{});
 bg.style.display='flex';info.textContent='⏳ asking the PC for a sharp picture…';
 const d=await api('/cmd',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({cmd:'shot',hd:true})});
 let k=null;for(let i=0;i<90;i++){await new Promise(r=>setTimeout(r,i<20?300:1000));k=await api('/ack/'+d.id);if(k.id)break;k=null}
 if(!k){info.textContent='✖ the PC did not answer - is it online?';return}
 if(!k.ok){info.textContent='✖ '+(k.msg||'failed');return}
 const u=B+'/hd.jpg?t='+Date.now();document.getElementById('hdimg').src=u;
 document.getElementById('hddl').href=B+'/hd.jpg?dl=1&t='+Date.now();document.getElementById('hdopen').href=u;
 info.textContent='✔ '+k.msg+' · '+new Date().toLocaleTimeString()}
function hdZoom(){hdBig=!hdBig;const i=document.getElementById('hdimg'),w=document.getElementById('hdwrap');
 i.style.maxWidth=hdBig?'none':'100%';i.style.maxHeight=hdBig?'none':'100%';i.style.cursor=hdBig?'zoom-out':'zoom-in';
 w.style.alignItems=hdBig?'flex-start':'center';w.style.justifyContent=hdBig?'flex-start':'center';
 document.getElementById('hdz').textContent=hdBig?'🔍 Fit':'🔍 100%'}
// ---------- 🔗 guest links
async function guestDlg(){document.getElementById('gbg').style.display='flex';document.getElementById('gnew').innerHTML='';guestList()}
function fmtLeft(s){s=Math.max(0,s);return s>=86400?Math.floor(s/86400)+' d '+Math.floor(s%86400/3600)+' h':s>=3600?Math.floor(s/3600)+' h '+Math.floor(s%3600/60)+' min':Math.floor(s/60)+' min '+(s%60)+' s'}
async function guestList(){const d=await api('/guests');const el=document.getElementById('glist');
 el.innerHTML=(d.out||[]).map(g=>`<div class=row style="justify-content:space-between;border-bottom:1px solid #e2e8f0;padding:6px 0">
  <span>${g.label?'<b>'+g.label.replace(/[<>&]/g,'')+'</b> · ':''}ends in ${fmtLeft(g.left)}</span>
  <button style="background:#ffe4e6;color:#be123c" onclick="guestDel('${g.id}')">🗑 Delete</button></div>`).join('')||'No active links.'}
async function guestNew(){const m=+document.getElementById('gmin2').value||+document.getElementById('gmin').value;
 const d=await api('/guest',{method:'POST',headers:{'Content-Type':'application/json'},
  body:JSON.stringify({minutes:m,label:document.getElementById('glabel').value})});
 if(!d.ok){alert(d.error||'failed');return}
 const url=location.origin+d.path;
 document.getElementById('gnew').innerHTML=`<div style="background:#dcfce7;border-radius:10px;padding:10px;margin-bottom:10px">✔ Link ready - ends in ${fmtLeft(Math.round(d.exp-Date.now()/1000))}<br>
  <input id=gurl value="${url}" style="width:100%;margin:6px 0;padding:8px" onclick="this.select()" readonly>
  <button class=main onclick="navigator.clipboard.writeText(document.getElementById('gurl').value).then(()=>this.textContent='✔ Copied')">📋 Copy link</button>
  ${navigator.share?`<button onclick="navigator.share({url:document.getElementById('gurl').value,title:'Live screen'})">📤 Share</button>`:''}</div>`;
 guestList()}
async function guestDel(id){if(!confirm('Delete this guest link? It stops working at once.'))return;
 await fetch('/ui/guest/'+id,{method:'DELETE'});guestList()}
setInterval(()=>{if(document.getElementById('gbg').style.display=='flex')guestList()},5000);
paint(); tick(); setInterval(tick,1000);

/* ▦ Grid over the screen picture (only on this page; not sent to the PC) */
const GR={on:true,c:10,r:10,cv:null,last:''};
try{const g=JSON.parse(localStorage.getItem('kp_grid')||'null');if(g){GR.on=!!g.on;GR.c=g.c||10;GR.r=g.r||10}}catch(e){}
function gridSave(){try{localStorage.setItem('kp_grid',JSON.stringify({on:GR.on,c:GR.c,r:GR.r}))}catch(e){}}
function gridUi(){const t=GR.on?'on':'';['gridbtn','fsgrid'].forEach(i=>{const b=document.getElementById(i);if(b)b.classList.toggle('on',GR.on)});
 const b=document.getElementById('gridbtn');if(b){b.textContent=GR.on?'▦ Grid '+GR.c+'×'+GR.r:'▦ Grid';b.style.background=GR.on?'#16a34a':'';b.style.color=GR.on?'#fff':''}
 const sel=document.getElementById('gridsel');if(sel){const v=GR.c==GR.r&&[5,10,20].includes(GR.c)?String(GR.c):'';
  if(!v){let o=sel.querySelector('option[data-x]');if(!o){o=document.createElement('option');o.dataset.x=1;sel.insertBefore(o,sel.lastChild)}
   o.value='x';o.textContent=GR.c+'×'+GR.r;sel.value='x'}else sel.value=v}}
function gridToggle(){GR.on=!GR.on;gridSave();gridUi();GR.last=''}
function gridSet(v){if(v=='c'){const a=prompt('Grid: columns × rows (e.g. 10x10, 6x12)',GR.c+'x'+GR.r);
  const m=a&&a.match(/^\\s*(\\d+)\\s*[x×*, ]\\s*(\\d+)\\s*$/);if(m){GR.c=Math.min(60,Math.max(1,+m[1]));GR.r=Math.min(60,Math.max(1,+m[2]))}}
 else if(v!='x'){GR.c=GR.r=+v}
 GR.on=true;gridSave();gridUi();GR.last=''}
function gridDraw(){requestAnimationFrame(gridDraw);
 const im=document.getElementById('screen');if(!GR.cv){GR.cv=document.createElement('canvas');
  GR.cv.style.cssText='position:fixed;pointer-events:none;z-index:2147483000;left:0;top:0';document.body.appendChild(GR.cv)}
 const cv=GR.cv;if(!GR.on||!im||!im.naturalWidth||!im.offsetParent&&getComputedStyle(im).position!='fixed'){if(cv.style.display!='none')cv.style.display='none';GR.last='';return}
 const R=im.getBoundingClientRect();if(R.width<4||R.height<4){cv.style.display='none';return}
 // the picture inside the box (object-fit: contain)
 const k=Math.min(R.width/im.naturalWidth,R.height/im.naturalHeight),w=im.naturalWidth*k,h=im.naturalHeight*k;
 const x=R.left+(R.width-w)/2,y=R.top+(R.height-h)/2,key=[x,y,w,h,GR.c,GR.r].map(Math.round).join(',');
 if(key==GR.last)return;GR.last=key;
 const d=window.devicePixelRatio||1;cv.style.display='block';cv.style.left=x+'px';cv.style.top=y+'px';
 cv.style.width=w+'px';cv.style.height=h+'px';cv.width=Math.round(w*d);cv.height=Math.round(h*d);
 const g=cv.getContext('2d');g.setTransform(d,0,0,d,0,0);g.clearRect(0,0,w,h);
 const cw=w/GR.c,ch=h/GR.r;g.lineWidth=1;
 for(let i=1;i<GR.c;i++){const X=Math.round(i*cw)+.5;g.strokeStyle='rgba(0,0,0,.45)';g.beginPath();g.moveTo(X+1,0);g.lineTo(X+1,h);g.stroke();
  g.strokeStyle='rgba(255,64,64,.85)';g.beginPath();g.moveTo(X,0);g.lineTo(X,h);g.stroke()}
 for(let j=1;j<GR.r;j++){const Y=Math.round(j*ch)+.5;g.strokeStyle='rgba(0,0,0,.45)';g.beginPath();g.moveTo(0,Y+1);g.lineTo(w,Y+1);g.stroke();
  g.strokeStyle='rgba(255,64,64,.85)';g.beginPath();g.moveTo(0,Y);g.lineTo(w,Y);g.stroke()}
 const fz=Math.max(9,Math.min(13,Math.min(cw,ch)/3));g.font='bold '+fz+'px sans-serif';g.textBaseline='top';
 const lab=(t,X,Y)=>{const m=g.measureText(t).width;g.fillStyle='rgba(0,0,0,.6)';g.fillRect(X,Y,m+6,fz+4);g.fillStyle='#fff';g.fillText(t,X+3,Y+2)};
 if(cw>=14)for(let i=0;i<GR.c;i++)lab(String(i+1),i*cw+2,2);
 if(ch>=14)for(let j=0;j<GR.r;j++)lab(j<26?String.fromCharCode(65+j):String(j+1),2,j*ch+2+(j?0:fz+6))}
gridUi();requestAnimationFrame(gridDraw);

/* 🔍 how big the screen picture shows on this page (per device, this browser) */
const VK='kp_view_'+{{ name|tojson }};
function viewSet(v){const im=document.getElementById('screen');if(!im)return;
 try{localStorage.setItem(VK,v)}catch(e){}
 const W={phone:'412px',s:'300px',m:'520px'};
 im.style.margin='0 auto';im.style.objectFit='contain';
 if(v=='full'){im.style.width='100%';im.style.maxWidth='';im.style.maxHeight=''}
 else if(v=='fit'){im.style.width='auto';im.style.maxWidth='100%';im.style.maxHeight='calc(100vh - 150px)'}
 else if(/^w\\d+$/.test(v)){im.style.width=v.slice(1)+'px';im.style.maxWidth='100%';im.style.maxHeight=''}
 else{im.style.width=W[v]||'auto';im.style.maxWidth='100%';im.style.maxHeight=''}
 const sel=document.getElementById('viewsel');if(sel){let o=sel.querySelector('option[data-w]');
  if(/^w\\d+$/.test(v)){if(!o){o=document.createElement('option');o.dataset.w=1;sel.appendChild(o)}o.value=v;o.textContent='↔ '+v.slice(1)+' px (dragged)'}
  sel.value=v}GR.last=''}
/* ↘ drag the corner of the screen picture to make it bigger or smaller */
const RZ={h:null,drag:null};
function rzLoop(){requestAnimationFrame(rzLoop);const im=document.getElementById('screen');
 if(!RZ.h){RZ.h=document.createElement('div');RZ.h.title='Drag to make the screen bigger or smaller';RZ.h.textContent='↘';
  RZ.h.style.cssText='position:fixed;z-index:2147483001;width:28px;height:28px;border-radius:8px 0 8px 0;background:#4f46e5;color:#fff;'+
   'font:bold 16px sans-serif;display:flex;align-items:center;justify-content:center;cursor:nwse-resize;touch-action:none;box-shadow:0 2px 6px #0005;user-select:none';
  document.body.appendChild(RZ.h);
  RZ.h.addEventListener('pointerdown',e=>{e.preventDefault();RZ.h.setPointerCapture(e.pointerId);
   RZ.drag={x:e.clientX,w:im.getBoundingClientRect().width}});
  RZ.h.addEventListener('pointermove',e=>{if(!RZ.drag)return;const par=im.parentElement.getBoundingClientRect().width;
   const w=Math.round(Math.max(160,Math.min(par,RZ.drag.w+2*(e.clientX-RZ.drag.x))));
   im.style.width=w+'px';im.style.maxWidth='100%';im.style.maxHeight='';GR.last=''});
  const end=()=>{if(!RZ.drag)return;RZ.drag=null;viewSet('w'+Math.round(im.getBoundingClientRect().width))};
  RZ.h.addEventListener('pointerup',end);RZ.h.addEventListener('pointercancel',end)}
 const fs=im&&im.closest('#fs');const on=im&&im.naturalWidth&&im.offsetParent&&!(fs&&getComputedStyle(fs).display!='none');
 if(!on){RZ.h.style.display='none';return}
 const R=im.getBoundingClientRect();if(R.bottom<0||R.top>innerHeight){RZ.h.style.display='none';return}
 const k=Math.min(R.width/im.naturalWidth,R.height/im.naturalHeight),w=im.naturalWidth*k,h=im.naturalHeight*k;
 RZ.h.style.display='flex';RZ.h.style.left=(R.left+(R.width+w)/2-28)+'px';RZ.h.style.top=(R.top+(R.height+h)/2-28)+'px'}
requestAnimationFrame(rzLoop);
(()=>{let v='';try{v=localStorage.getItem(VK)||''}catch(e){}viewSet(v||'fit')})();

/* 🚀 Fast live screen: the PC sends its screen as live video (WebRTC) right
   to this page. Clicks, keys, grid keep working on top (the picture stays
   under the video for them). Nothing is recorded. */
const FV={sid:null,pc:null,after:0,v:null,prevEvery:null,t:null};
async function fvApi(p,b){const r=await fetch(p,{method:b?'POST':'GET',headers:{'Content-Type':'application/json'},body:b?JSON.stringify(b):undefined});
 if(r.status==401){location='/login';throw 0}return r.json()}
function fvSend(m){if(FV.sid)return fvApi('/ui/cam/'+FV.sid+'/send',m).catch(()=>{})}
function fvBtn(t,on){['fastbtn','fsfast'].forEach(i=>{const b=document.getElementById(i);if(!b)return;b.classList.toggle('on',!!on);
  if(i=='fastbtn'){b.textContent=t;b.style.background=on?'#16a34a':'';b.style.color=on?'#fff':''}})}
async function fastToggle(){if(FV.sid)return fastStop();
 if(!img.naturalWidth)cmd('shot',{});            // one picture so clicks know the size
 fvBtn('🚀 connecting…',true);
 let r;try{r=await fvApi('/ui/cam/'+encodeURIComponent(NAME)+'/start',{src:'screen',q:document.getElementById('fastq').value})}
 catch(e){fvBtn('🚀 Fast');return}
 FV.sid=r.sid;FV.after=0;const pc=FV.pc=new RTCPeerConnection({iceServers:r.ice});
 pc.addTransceiver('video',{direction:'recvonly'});
 if(!FV.v){const v=FV.v=document.createElement('video');v.autoplay=true;v.muted=true;v.playsInline=true;
  v.style.cssText='position:fixed;pointer-events:none;z-index:2147482990;background:#000;object-fit:fill;display:none';document.body.appendChild(v)}
 pc.ontrack=e=>{FV.v.srcObject=new MediaStream([e.track])};
 pc.onicecandidate=e=>{if(e.candidate)fvSend({type:'cand',c:e.candidate.toJSON()})};
 pc.onconnectionstatechange=()=>{const s=pc.connectionState;
  if(s=='connected'){fvBtn('🚀 FAST',true);const ev=document.getElementById('every');
   if(FV.prevEvery==null){FV.prevEvery=ev.value;if(live){ev.value='5';shotCmd('5')}}}   // fewer pictures while video runs
  else if(s=='failed'){alert('🚀 Fast video could not connect.\\nThe normal live pictures keep working.');fastStop()}};
 await pc.setLocalDescription(await pc.createOffer());
 fvSend({type:'offer',sdp:pc.localDescription.sdp});
 FV.t=setTimeout(()=>{if(FV.pc&&!FV.pc.remoteDescription){alert('🚀 The PC did not answer.\\nIt needs the newest KeyPresser app (with fast video) and must be online.');fastStop()}},30000);
 fvPoll(FV.sid)}
async function fvPoll(my){while(FV.sid==my){let r;try{r=await fvApi('/ui/cam/'+my+'/recv?after='+FV.after+'&wait=15')}catch(e){await new Promise(x=>setTimeout(x,1500));continue}
 if(FV.sid!=my)return;if(r.ended)return fastStop(true);FV.after=r.n;
 for(const m of r.msgs){try{
  if(m.type=='answer')await FV.pc.setRemoteDescription({type:'answer',sdp:m.sdp});
  else if(m.type=='cand'&&m.c)await FV.pc.addIceCandidate(m.c);
  else if(m.type=='state'&&m.err){alert('🚀 '+m.err);return fastStop()}
  else if(m.type=='bye')return fastStop(true)}catch(e){console.log(e)}}}}
async function fastStop(quiet){const s=FV.sid;FV.sid=null;clearTimeout(FV.t);
 if(FV.pc){try{FV.pc.close()}catch(e){}}FV.pc=null;if(FV.v){FV.v.style.display='none';FV.v.srcObject=null}
 if(FV.prevEvery!=null){const ev=document.getElementById('every');ev.value=FV.prevEvery;if(live)shotCmd(FV.prevEvery);FV.prevEvery=null}
 fvBtn('🚀 Fast');if(s){try{await fvApi('/ui/cam/'+s+'/stop',{})}catch(e){}}}
function fvLoop(){requestAnimationFrame(fvLoop);const v=FV.v;if(!v)return;
 if(!FV.sid||!v.videoWidth||!img.offsetParent&&getComputedStyle(img).position!='fixed'){v.style.display='none';return}
 const R=img.getBoundingClientRect(),nw=img.naturalWidth||v.videoWidth,nh=img.naturalHeight||v.videoHeight;
 const k=Math.min(R.width/nw,R.height/nh),w=nw*k,h=nh*k;
 v.style.display='block';v.style.left=(R.left+(R.width-w)/2)+'px';v.style.top=(R.top+(R.height-h)/2)+'px';v.style.width=w+'px';v.style.height=h+'px'}
requestAnimationFrame(fvLoop);
addEventListener('pagehide',()=>{if(FV.sid)navigator.sendBeacon('/ui/cam/'+FV.sid+'/stop',new Blob(['{}'],{type:'application/json'}))});
</script></body></html>"""


FILES_HTML = r"""<!doctype html><html><head><meta name=viewport
content="width=device-width,initial-scale=1"><title>{{name or "Library"}} - files</title>
<link rel=stylesheet href="https://cdnjs.cloudflare.com/ajax/libs/codemirror/5.65.16/codemirror.min.css">
<link rel=stylesheet href="https://cdnjs.cloudflare.com/ajax/libs/codemirror/5.65.16/addon/dialog/dialog.min.css">
<link rel=stylesheet href="https://cdnjs.cloudflare.com/ajax/libs/codemirror/5.65.16/addon/fold/foldgutter.min.css">
<link rel=stylesheet href="https://cdnjs.cloudflare.com/ajax/libs/codemirror/5.65.16/theme/material-darker.min.css">
<style>""" + BASE_CSS + r"""
html,body{height:100%}body{display:flex;flex-direction:column}
#tools{display:flex;flex-wrap:wrap;gap:6px;align-items:center;padding:8px 10px;
background:#fff;border-bottom:1px solid #e2e8f0}
#tools button{padding:8px 11px;font-size:14px}#tools select{padding:7px;font-size:15px}
#tools .sep{width:1px;height:26px;background:#e2e8f0}
#wrap{flex:1;min-height:0;position:relative}
.CodeMirror,#plain{position:absolute;inset:0;height:100%!important;font-size:14px;
font-family:Consolas,Menlo,monospace}#plain{width:100%;border:0;padding:8px;resize:none}
#msg{padding:6px 12px;font-size:13px;background:#eef2ff;color:#3730a3;min-height:28px;
display:flex;gap:10px;align-items:center;flex-wrap:wrap}#msg.bad{background:#ffe4e6;color:#be123c}
#msg.ok{background:#dcfce7;color:#15803d}.dirty{color:#e11d48;font-weight:700}
.cm-err-line{background:#fecdd3!important}
.vseg{display:inline-flex;border-radius:10px;overflow:hidden;border:1px solid #c7d2fe}
.vseg button{border-radius:0!important;background:#eef2ff;color:#3730a3}.vseg button.on{background:#4f46e5;color:#fff}
#stepsview{flex:1;min-height:0;overflow:auto;padding:10px;background:#f1f5f9}
.stabs{display:flex;gap:6px;flex-wrap:wrap;margin-bottom:8px}.stabs button{background:#fff;border:1px solid #e2e8f0}
.stabs button.on{background:#4f46e5;color:#fff}.stabs small{opacity:.7}
.sset{background:#fff;border-radius:12px;padding:8px 10px;margin-bottom:8px;border:1px solid #e2e8f0}
.sset details{margin-top:6px}.sset summary{cursor:pointer;font-weight:600;color:#4338ca}
.srow{display:flex;flex-wrap:wrap;gap:8px;align-items:flex-end;margin:6px 0}
.sf{display:flex;flex-direction:column;font-size:12px;color:#64748b;gap:2px}.sf.full{width:100%}
.sf input,.sf select,.sf textarea,.srow>input{font-size:14px;padding:6px 8px;border:1px solid #cbd5e1;border-radius:8px;color:#0f172a;background:#fff}
.sf input.w{min-width:min(420px,80vw)}.sf textarea{width:100%;box-sizing:border-box;font-family:inherit}
.sf.ck{flex-direction:row;align-items:center;gap:6px;font-size:13px;color:#334155;padding-bottom:6px}
.scard{background:#fff;border:1px solid #e2e8f0;border-radius:12px;margin:6px 0;overflow:hidden}
.scard.open{border-color:#818cf8;box-shadow:0 2px 12px #4f46e522}
.shead{display:flex;gap:10px;align-items:flex-start;padding:9px 10px;cursor:pointer}
.snum{min-width:28px;height:28px;border-radius:8px;background:#eef2ff;color:#4338ca;font-weight:700;display:flex;align-items:center;justify-content:center;font-size:13px}
.sbody{flex:1;min-width:0;word-break:break-word;font-size:14px}.sbtn{display:flex;gap:3px;flex-shrink:0}
.sbtn button{padding:5px 7px;font-size:13px;background:#f1f5f9}
.badge{display:inline-block;font-size:11px;background:#f1f5f9;color:#475569;border-radius:6px;padding:1px 6px;margin-left:4px}
.badge.once{background:#fef3c7;color:#92400e}
.sform{padding:4px 12px 12px;border-top:1px dashed #e2e8f0;background:#fafbff}
.ssec{margin-top:10px}.ssec>b{display:block;color:#4338ca;font-size:13px;margin-bottom:2px}
.br{border-left:4px solid #22c55e;background:#f0fdf4;border-radius:8px;padding:6px 10px;margin:6px 0}
.br.no{border-color:#f43f5e;background:#fff1f2}
.gm{border:1px solid #fecaca;background:#fff7f7;border-radius:10px;padding:8px 10px;margin:8px 0}
.gq{background:#0f172a;color:#a7f3d0;padding:6px 8px;border-radius:8px;font-size:13px;white-space:pre-wrap}
.mono{font-family:Consolas,Menlo,monospace}
.subs{margin:0 8px 8px 30px;border-left:3px solid #c7d2fe;padding-left:8px}
.addrow{display:flex;gap:6px;margin:8px 0;flex-wrap:wrap}.addrow select{padding:7px;border-radius:8px}
button.paste{background:#dcfce7!important;border:1px solid #86efac!important;color:#166534}
.clipinfo{align-self:center;font-size:12px;background:#eef2ff;border-radius:99px;padding:4px 10px;color:#3730a3}
.imbody{max-height:60vh;overflow:auto;margin:8px 0}.imseq{border:1px solid #e2e8f0;border-radius:12px;padding:8px 10px;margin:8px 0}
.imst{display:block;padding:3px 0;font-size:13px;cursor:pointer}.imst input{vertical-align:middle}
.raw{margin-top:10px}.raw summary{cursor:pointer;color:#64748b;font-size:13px}.raw textarea{width:100%;box-sizing:border-box;font-family:Consolas,monospace;font-size:12.5px}
.sprob{background:#fff1f2;color:#be123c;border:1px solid #fecdd3;border-radius:10px;padding:8px 10px;margin-bottom:8px;font-size:13px}
body.dark #stepsview{background:#0f172a}body.dark .scard,body.dark .sset{background:#1e293b;border-color:#334155;color:#e2e8f0}
body.dark .sform{background:#172033}body.dark .sf input,body.dark .sf select,body.dark .sf textarea{background:#0f172a;color:#e2e8f0;border-color:#334155}
@media(max-width:640px){.shead{flex-wrap:wrap}.sbtn{width:100%;justify-content:flex-end}.subs{margin-left:10px}.sf input.w{min-width:70vw}}

body.dark #tools{background:#1e293b;border-color:#334155}body.dark{background:#0f172a}
body.dark #msg{background:#1e293b;color:#cbd5e1}body.dark #plain{background:#212121;color:#eee}
@media(max-width:640px){ #tools{flex-wrap:nowrap;overflow-x:auto;scrollbar-width:none;padding:6px 8px}#tools::-webkit-scrollbar{display:none}
#tools>*{flex:0 0 auto}#tools button{padding:7px 9px;font-size:13px}#tools .lbl,header .lbl{display:none}#msg{font-size:12px;padding:4px 10px}
#tools .sep{display:none}#fsel{flex:0 0 62vw!important;max-width:62vw}}
</style><script src="/ui/runpop.js"></script></head><body>
<header>{% if name %}<a href="/pc/{{name|urlencode}}">⬅</a><b>📝 {{name}}</b><span id=badge></span>
{% else %}<a href="/">⬅</a><b>📚 Library</b><span class="muted lbl" style="color:#c7d2fe">files kept on the server - send them to any PC</span>{% endif %}
<span style="flex:1"></span>{% if name %}<a href="/library" style="background:#ffffff1f;padding:7px 10px;border-radius:10px">📚<span class=lbl> Library</span></a>{% endif %}
<span id=ver class=muted style="color:#c7d2fe"></span></header><div class=bar></div>
<div id=tools>
 <select id=fsel onchange="pick()"></select>
 <button onclick="newFile()" title="New file">➕<span class=lbl> New</span></button>
 <button onclick="load()" title="Get the file again">⟳<span class=lbl> Reload</span></button>
 <button class=main onclick="save()" title="Ctrl+S">💾<span class=lbl id=savelbl> Save</span></button>
 <button onclick="sendDlg()" title="Send this file to one or more PCs">📤<span class=lbl> Send to PCs</span></button>
 <button onclick="toLib()" id=tolib title="Keep a copy on the server">📚<span class=lbl> Copy to library</span></button>
 <button onclick="delLib()" id=dellib style="display:none" title="Delete from the library">🗑</button>
 <span class=sep></span>
 <span class=vseg><button id=vjson class=on onclick="view('json')">📝<span class=lbl> JSON</span></button><button id=vsteps onclick="view('steps')">🧩<span class=lbl> Steps</span></button></span>
 <span class=sep></span>
 <button onclick="find()" title="Ctrl+F">🔍<span class=lbl> Find</span></button>
 <button onclick="ex('findNext')" title="Ctrl+G">⬇<span class=lbl> Next</span></button>
 <button onclick="ex('findPrev')" title="Shift+Ctrl+G">⬆</button>
 <button onclick="ex('replace')" title="Shift+Ctrl+F">⇄<span class=lbl> Replace</span></button>
 <button onclick="ex('replaceAll')">⇄⇄<span class=lbl> All</span></button>
 <button onclick="ex('jumpToLine')" title="Alt+G">↧<span class=lbl> Line</span></button>
 <span class=sep></span>
 <button onclick="copyAll()">📋<span class=lbl> Copy all</span></button>
 <button onclick="pretty()">✨<span class=lbl> Format</span></button>
 <button onclick="check(true)">✔<span class=lbl> Check</span></button>
 <button onclick="wrapT()" id=wbtn>↩<span class=lbl> Wrap</span></button>
 <button onclick="fontSz(1)">A+</button><button onclick="fontSz(-1)">A-</button>
 <button onclick="down()">⬇<span class=lbl> Download</span></button>
 <button onclick="upl.click()" title="Open .json files from this computer">⬆<span class=lbl> Upload</span></button>
 <input type=file id=upl multiple accept=".json,application/json,text/plain" style="display:none" onchange="openLocal(this)">
 <button onclick="dark()">◐</button>
</div>
<div id=msg>Pick a file.</div>
<div id=wrap><textarea id=plain style="display:none"></textarea></div>
<div id=stepsview style="display:none"></div>
<div id=dlgbg style="display:none;position:fixed;inset:0;background:#0008;z-index:60;align-items:center;justify-content:center;padding:10px">
 <div class=card id=dlg style="max-width:520px;width:100%;max-height:90vh;overflow:auto"></div></div>
<script src="https://cdnjs.cloudflare.com/ajax/libs/codemirror/5.65.16/codemirror.min.js"></script>
<script src="https://cdnjs.cloudflare.com/ajax/libs/codemirror/5.65.16/mode/javascript/javascript.min.js"></script>
<script src="https://cdnjs.cloudflare.com/ajax/libs/codemirror/5.65.16/addon/dialog/dialog.min.js"></script>
<script src="https://cdnjs.cloudflare.com/ajax/libs/codemirror/5.65.16/addon/search/searchcursor.min.js"></script>
<script src="https://cdnjs.cloudflare.com/ajax/libs/codemirror/5.65.16/addon/search/search.min.js"></script>
<script src="https://cdnjs.cloudflare.com/ajax/libs/codemirror/5.65.16/addon/search/jump-to-line.min.js"></script>
<script src="https://cdnjs.cloudflare.com/ajax/libs/codemirror/5.65.16/addon/edit/matchbrackets.min.js"></script>
<script src="https://cdnjs.cloudflare.com/ajax/libs/codemirror/5.65.16/addon/edit/closebrackets.min.js"></script>
<script src="https://cdnjs.cloudflare.com/ajax/libs/codemirror/5.65.16/addon/fold/foldcode.min.js"></script>
<script src="https://cdnjs.cloudflare.com/ajax/libs/codemirror/5.65.16/addon/fold/foldgutter.min.js"></script>
<script src="https://cdnjs.cloudflare.com/ajax/libs/codemirror/5.65.16/addon/fold/brace-fold.min.js"></script>
<script src="https://cdnjs.cloudflare.com/ajax/libs/codemirror/5.65.16/addon/selection/active-line.min.js"></script>
<script>
const NAME={{name|tojson}}; const B=NAME?'/ui/pc/'+encodeURIComponent(NAME):'';
let S={}, LIB=[], extra=[], cm=null, cur='', saved='', errLine=null, fsz=+(localStorage.kpFsz||14);
const $=id=>document.getElementById(id);
const sleep=ms=>new Promise(r=>setTimeout(r,ms));
function msg(t,cls){const m=$('msg');m.className=cls||'';m.innerHTML=t+' <span id=dmark class=dirty style="display:none">● not saved</span>';dirty()}
function esc(t){return String(t).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]))}
async function jget(u,opt){const r=await fetch(u,Object.assign({cache:'no-store'},opt||{}));if(r.status==401){location='/login';throw 0}
 const d=await r.json().catch(()=>({}));if(!r.ok&&!d.error)d.error='error '+r.status;return d}
function post(u,d,m){return jget(u,{method:m||'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(d||{})})}
const isLib=f=>f.startsWith('lib:'), libName=f=>f.slice(4);
const baseName=f=>isLib(f)?libName(f):f.split('/').pop();
// ---- editor (CodeMirror, or a plain box if it could not load)
function setupEditor(){
 if(window.CodeMirror){
  cm=CodeMirror($('wrap'),{mode:{name:'javascript',json:true},lineNumbers:true,matchBrackets:true,
   autoCloseBrackets:true,foldGutter:true,gutters:['CodeMirror-linenumbers','CodeMirror-foldgutter'],
   styleActiveLine:true,lineWrapping:localStorage.kpWrap=='1',tabSize:2,indentUnit:1,
   theme:document.body.classList.contains('dark')?'material-darker':'default',
   extraKeys:{'Ctrl-S':()=>save(),'Cmd-S':()=>save(),'Ctrl-H':'replace','Alt-G':'jumpToLine'}});
  cm.on('change',()=>{clearErr();dirty()});
 } else { const p=$('plain');p.style.display='block';p.addEventListener('input',dirty);
  p.addEventListener('keydown',e=>{if((e.ctrlKey||e.metaKey)&&e.key=='s'){e.preventDefault();save()}});
  msg('Simple editor (the code editor could not load from the internet).') }
 fontSz(0)}
function getT(){return cm?cm.getValue():$('plain').value}
function setT(t){if(cm){cm.setValue(t);cm.clearHistory()}else $('plain').value=t}
function ex(c){if(cm){cm.focus();cm.execCommand(c)}else if(c.startsWith('find')||c.startsWith('replace'))find()}
function find(){if(cm){cm.focus();cm.execCommand('find');return}
 const q=prompt('Find:');if(!q)return;const p=$('plain');const i=p.value.indexOf(q,p.selectionEnd);
 const j=i<0?p.value.indexOf(q):i;if(j<0){msg('Not found: '+esc(q),'bad');return}
 p.focus();p.setSelectionRange(j,j+q.length)}
function dirty(){const d=!!cur&&getT()!==saved;document.title=(d?'● ':'')+(NAME||'Library')+' - files';
 const el=$('dmark');if(el)el.style.display=d?'':'none'}
window.addEventListener('beforeunload',e=>{if(cur&&getT()!==saved){e.preventDefault();e.returnValue=''}});
function wrapT(){const w=localStorage.kpWrap!='1';localStorage.kpWrap=w?'1':'0';if(cm)cm.setOption('lineWrapping',w)}
function fontSz(d){fsz=Math.max(10,Math.min(26,fsz+d));localStorage.kpFsz=fsz;
 const el=cm?cm.getWrapperElement():$('plain');el.style.fontSize=fsz+'px';if(cm)cm.refresh()}
function dark(){const d=!document.body.classList.contains('dark');document.body.classList.toggle('dark',d);
 localStorage.kpDark=d?'1':'0';if(cm)cm.setOption('theme',d?'material-darker':'default')}
if(localStorage.kpDark=='1')document.body.classList.add('dark');
function clearErr(){if(cm&&errLine!=null){cm.removeLineClass(errLine,'background','cm-err-line');errLine=null}}
function check(show){clearErr();const t=getT();
 try{const v=JSON.parse(t); if(typeof v!='object'||Array.isArray(v)||v===null)throw new Error('the file must be { … }');
  if(show)msg('✔ Valid JSON - '+Object.keys(v).length+' top keys'+(Array.isArray(v.seqs)?' · project with '+v.seqs.length+' sequence(s)':''),'ok'); return v}
 catch(e){let ln=null,col=null;const m=/line (\d+) column (\d+)/.exec(e.message), p=/position (\d+)/.exec(e.message);
  if(m){ln=+m[1]-1;col=+m[2]-1}else if(p){const pre=t.slice(0,+p[1]);ln=pre.split('\n').length-1;col=pre.length-pre.lastIndexOf('\n')-1}
  if(cm&&ln!=null){errLine=ln;cm.addLineClass(ln,'background','cm-err-line');cm.setCursor({line:ln,ch:col});cm.scrollIntoView(null,120)}
  msg('✖ Not valid JSON'+(ln!=null?' at line '+(ln+1)+', column '+(col+1):'')+': '+esc(e.message),'bad'); return null}}
function pretty(){const v=check(false);if(!v)return;
 if(cm){const c=cm.getCursor();cm.setValue(JSON.stringify(v,null,1));cm.setCursor(c)}else $('plain').value=JSON.stringify(v,null,1);
 msg('✨ Formatted','ok')}
async function copyAll(){const t=getT();
 try{await navigator.clipboard.writeText(t)}catch(e){const a=document.createElement('textarea');a.value=t;
  document.body.appendChild(a);a.select();document.execCommand('copy');a.remove()}
 msg('📋 Copied '+t.length.toLocaleString()+' characters','ok')}
function down(){if(!cur)return;const a=document.createElement('a');
 a.href=URL.createObjectURL(new Blob([getT()],{type:'application/json'}));
 a.download=(NAME?NAME+' - ':'')+baseName(cur);a.click()}
// ---- file list
function pcFiles(){return NAME?['keypresser_settings.json'].concat((S.projects||[]).map(p=>'projects/'+p+'.json')):[]}
function allFiles(){return pcFiles().concat(LIB.map(f=>'lib:'+f.name)).concat(extra)}
function label(f){if(isLib(f))return '📚 '+libName(f);if(f=='keypresser_settings.json')return '⚙ '+f;
 return '📁 '+f.slice(9,-5)+(S.project&&f=='projects/'+S.project+'.json'?'  (open now)':'')}
function fillSel(){const sel=$('fsel'),L=allFiles();const sig=L.join('|')+cur;if(sel._sig==sig)return;sel._sig=sig;
 const pc=pcFiles().concat(extra.filter(f=>!isLib(f))), lib=LIB.map(f=>'lib:'+f.name).concat(extra.filter(isLib));
 const o=f=>`<option value="${esc(f)}"${f==cur?' selected':''}>${esc(label(f))}</option>`;
 sel.innerHTML='<option value="">- pick a file -</option>'+
  (NAME?`<optgroup label="💻 On ${esc(NAME)}">${pc.map(o).join('')}</optgroup>`:'')+
  `<optgroup label="📚 Library on the server">${lib.length?lib.map(o).join(''):'<option disabled>(empty - upload or copy files here)</option>'}</optgroup>`;
 const l=isLib(cur);$('dellib').style.display=l?'':'none';$('tolib').style.display=cur&&!l?'':'none';
 $('savelbl').textContent=l?' Save to library':(NAME&&cur?' Save to PC':' Save')}
function setCur(f){cur=f;history.replaceState(null,'','#'+encodeURIComponent(f));$('fsel')._sig='';fillSel()}
function pick(){const v=$('fsel').value;if(!v)return;
 if(cur&&getT()!==saved&&!confirm('You have changes that are not saved. Open the other file anyway?')){$('fsel').value=cur;return}
 setCur(v);load(true)}
async function libList(){const d=await jget('/ui/library');LIB=Array.isArray(d)?d:[];extra=extra.filter(f=>!(isLib(f)&&LIB.some(x=>'lib:'+x.name==f)));fillSel()}
// ---- PC commands
async function pcCmd(pc,c,args){
 const d=await post('/ui/pc/'+encodeURIComponent(pc)+'/cmd',Object.assign({cmd:c},args||{}));
 if(d.error)return {ok:false,msg:d.error};
 for(let i=0;i<120;i++){await sleep(i<20?250:1000);
  const k=await jget('/ui/pc/'+encodeURIComponent(pc)+'/ack/'+d.id); if(k.id)return k}
 return {ok:false,msg:'the PC did not answer - is it online?'}}
async function load(force){if(!cur)return;
 if(!force&&saved&&getT()!==saved&&!confirm('Throw away your changes and get the file again?'))return;
 if(extra.includes(cur)){msg('New file - not saved yet');return}
 if(isLib(cur)){const f=await jget('/ui/library/file?name='+encodeURIComponent(libName(cur)));
  if(f.error){msg('✖ '+esc(f.error),'bad');return}
  saved=f.text;setT(f.text);afterLoad();msg(`✔ 📚 <b>${esc(libName(cur))}</b> · ${(f.text.length/1024).toFixed(1)} KB · ${f.text.split('\n').length} lines · on the server`,'ok');return}
 msg('⏳ Asking '+esc(NAME)+' for '+esc(cur)+' …');
 const before=(await jget(B+'/file?path='+encodeURIComponent(cur))).time||0;
 const k=await pcCmd(NAME,'get_file',{path:cur});
 if(!k.ok){msg('✖ '+esc(k.msg||'failed'),'bad');return}
 let f={};for(let i=0;i<40;i++){f=await jget(B+'/file?path='+encodeURIComponent(cur));if((f.time||0)>before)break;await sleep(250)}
 if(typeof f.text!='string'){msg('✖ the file did not arrive','bad');return}
 saved=f.text;setT(f.text);afterLoad();
 msg(`✔ <b>${esc(cur)}</b> · ${(f.text.length/1024).toFixed(1)} KB · ${f.text.split('\n').length} lines · from the PC at ${new Date(f.time*1000).toLocaleTimeString()}`,'ok')}
function blockers(){if(VIEW!='steps'){try{const o=JSON.parse(getT());if(isProject(o))P=o;else return false}catch(e){return false}}
 const pr=problems();if(!pr.length)return false;msg('⚠ Fix before saving: '+esc(pr[0])+(pr.length>1?' (+'+(pr.length-1)+' more - see 🧩 Steps)':''),'bad');if(VIEW=='steps')drawSteps();return true}
async function save(){if(!cur){msg('Pick a file first, or ➕ New','bad');return}
 const v=check(false); if(!v)return; if(blockers())return; const text=getT();
 if(isLib(cur)){const d=await post('/ui/library/file',{name:libName(cur),text:text});
  if(d.error){msg('✖ '+esc(d.error),'bad');return}
  saved=text;extra=extra.filter(f=>f!=cur);await libList();msg('✔ Saved in the library: '+esc(libName(cur)),'ok');return}
 const live=cur=='keypresser_settings.json'||(S.project&&cur=='projects/'+S.project+'.json');
 if(live&&!confirm('Save '+cur+' on '+NAME+'?\nKeyPresser restarts there to load it (the old file is kept as .bak).'))return;
 msg('⏳ Saving on '+esc(NAME)+' …');
 const k=await pcCmd(NAME,'put_file',{path:cur,text:text,force:!!S.forceSave});
 if(k.ok){saved=text;extra=extra.filter(f=>f!=cur);msg('✔ '+esc(k.msg||'saved'),'ok')}
 else msg('✖ '+esc(k.msg||'not saved')+(/running/.test(k.msg||'')?' <button onclick="S.forceSave=true;save()">Stop it and save</button>':''),'bad')}
// ---- new / upload / library
function cleanName(n){n=String(n||'').trim().replace(/\.json$/i,'').replace(/[\\/:*?"<>|]+/g,'-').slice(0,80);return n}
const TEMPLATE='{\n "keypresser_project": 1,\n "seqs": [\n  {\n   "name": "Sequence 1",\n   "loops": "0",\n   "steps": []\n  }\n ],\n "cur": 0,\n "pvars": {}\n}\n';
function newFile(){
 dlg(`<h3 style="margin-top:0">➕ New file</h3>
  <label class=muted>Name</label><input id=nname style="width:100%" placeholder="My project">
  <div style="margin:10px 0;display:grid;gap:6px">
  ${NAME?`<label><input type=radio name=nwhere value=pc checked> 💻 New project on <b>${esc(NAME)}</b></label>`:''}
  <label><input type=radio name=nwhere value=lib ${NAME?'':'checked'}> 📚 New file in the library (send it to PCs later)</label></div>
  <label><input type=checkbox id=ncopy> Start from the file that's open now</label>
  <div style="display:flex;gap:8px;justify-content:flex-end;margin-top:12px"><button onclick="closeDlg()">Cancel</button>
  <button class=main onclick="newGo()">Create</button></div>`);setTimeout(()=>$('nname').focus(),50)}
function newGo(){const n=cleanName($('nname').value);if(!n){$('nname').focus();return}
 const where=(document.querySelector('input[name=nwhere]:checked')||{}).value||'lib';
 const f=where=='pc'?'projects/'+n+'.json':'lib:'+n+'.json';
 if(allFiles().includes(f)&&!confirm(baseName(f)+' already exists. Replace what is in the editor with a new one?'))return;
 const text=$('ncopy').checked&&cur?getT():TEMPLATE; closeDlg();
 if(!extra.includes(f))extra.push(f); setCur(f); saved=''; setT(text); afterLoad();
 msg('➕ New: <b>'+esc(baseName(f))+'</b> - edit it, then 💾 Save')}
async function openLocal(inp){const files=[...inp.files];inp.value='';if(!files.length)return;
 if(files.length>1||!cur){ // many files → straight into the library
  let ok=0,bad=[];for(const f of files){const t=await f.text();
   try{JSON.parse(t)}catch(e){bad.push(f.name);continue}
   const d=await post('/ui/library/file',{name:cleanName(f.name)+'.json',text:t});if(d.error)bad.push(f.name+' ('+d.error+')');else ok++}
  await libList();msg('⬆ '+ok+' file(s) added to the 📚 library'+(bad.length?' · not added: '+esc(bad.join(', ')):''),bad.length?'bad':'ok');
  if(ok&&files.length==1){setCur('lib:'+cleanName(files[0].name)+'.json');load(true)}return}
 const t=await files[0].text();
 if(!confirm('Put "'+files[0].name+'" into the editor (in place of '+baseName(cur)+')?\nNothing is saved until you press 💾 Save.\n\n(Cancel = add it to the library instead)')){
  const d=await post('/ui/library/file',{name:cleanName(files[0].name)+'.json',text:t});
  await libList();msg(d.error?'✖ '+esc(d.error):'📚 Added to the library: '+esc(files[0].name),d.error?'bad':'ok');return}
 setT(t);check(true);msg('Opened '+esc(files[0].name)+' - press 💾 Save to put it on '+esc(isLib(cur)?'the library':NAME))}
async function toLib(){if(!cur)return;const v=check(false);if(!v)return;
 const n=cleanName(prompt('Name in the library:',(NAME?NAME+' - ':'')+baseName(cur).replace(/\.json$/,'')));if(!n)return;
 if(LIB.some(x=>x.name==n+'.json')&&!confirm(n+'.json is already in the library. Replace it?'))return;
 const d=await post('/ui/library/file',{name:n+'.json',text:getT()});await libList();
 msg(d.error?'✖ '+esc(d.error):'📚 Copied to the library as <b>'+esc(n)+'.json</b>',d.error?'bad':'ok')}
async function delLib(){if(!isLib(cur))return;if(!confirm('Delete '+libName(cur)+' from the library?'))return;
 const d=await jget('/ui/library/file?name='+encodeURIComponent(libName(cur)),{method:'DELETE'});
 if(d.error){msg('✖ '+esc(d.error),'bad');return}
 cur='';saved='';setT('');await libList();msg('🗑 Deleted')}
// ---- send to PCs
function dlg(h){$('dlg').innerHTML=h;$('dlgbg').style.display='flex'}
function closeDlg(){$('dlgbg').style.display='none'}
$('dlgbg').addEventListener('click',e=>{if(e.target.id=='dlgbg')closeDlg()});
async function sendDlg(){if(!cur){msg('Pick or create a file first','bad');return}
 const v=check(false);if(!v)return;if(blockers())return;
 const pcs=await jget('/ui/pcs');const isSet=!Array.isArray(v.seqs)&&('seqs' in v||'gvars' in v||'remote' in v||cur.endsWith('keypresser_settings.json'));
 const def=cur.startsWith('projects/')?cur.slice(9,-5):baseName(cur).replace(/\.json$/,'').replace(/^.* - /,'');
 dlg(`<h3 style="margin-top:0">📤 Send to PCs</h3>
  <div class=muted style="margin-bottom:8px">Sends what is in the editor now${getT()!==saved?' (not saved yet - that is fine)':''}.</div>
  <b>Put it on the PC as</b>
  <div style="display:grid;gap:6px;margin:6px 0 10px">
   <label><input type=radio name=as value=project ${isSet?'':'checked'}> 📁 a project named <input id=pname value="${esc(def)}" style="width:55%"></label>
   <label><input type=radio name=as value=settings ${isSet?'checked':''}> ⚙ keypresser_settings.json <span class=muted>(each PC keeps its own server connection and Gemini key)</span></label></div>
  <b>PCs</b> <a href="#" onclick="document.querySelectorAll('.pcck').forEach(c=>c.checked=true);return false">all</a> ·
  <a href="#" onclick="document.querySelectorAll('.pcck').forEach(c=>c.checked=false);return false">none</a>
  <div style="display:grid;gap:4px;margin:6px 0 10px;max-height:40vh;overflow:auto">
  ${pcs.map(p=>`<label><input type=checkbox class=pcck value="${esc(p.name)}" ${p.name==NAME?'checked':''}> <span class="dot ${p.online?p.state:'offline'}"></span>${esc(p.name)} <span class=muted>${p.online?esc(p.state||''):'offline - it gets it when it comes online'}</span></label>`).join('')||'<span class=muted>No PCs yet</span>'}</div>
  <label><input type=checkbox id=sforce> If KeyPresser is running there: stop it and load the new file</label>
  <div id=sres style="margin-top:10px"></div>
  <div style="display:flex;gap:8px;justify-content:flex-end;margin-top:12px"><button onclick="closeDlg()">Close</button>
  <button class=main id=sgo onclick="sendGo()">📤 Send</button></div>`)}
async function sendGo(){const as=(document.querySelector('input[name=as]:checked')||{}).value;
 const pcs=[...document.querySelectorAll('.pcck:checked')].map(c=>c.value);if(!pcs.length){alert('Tick at least one PC');return}
 let path='keypresser_settings.json';
 if(as=='project'){const n=cleanName($('pname').value);if(!n){$('pname').focus();return}path='projects/'+n+'.json'}
 if(as=='settings'&&!confirm('Replace keypresser_settings.json on '+pcs.length+' PC(s)?\nKeyPresser restarts there. Their own server connection and Gemini key are kept.'))return;
 $('sgo').disabled=true;const res=$('sres');
 const d=await post('/ui/send',{pcs:pcs,path:path,text:getT(),force:$('sforce').checked});
 if(d.error){res.innerHTML='<span style="color:#be123c">✖ '+esc(d.error)+'</span>';$('sgo').disabled=false;return}
 const rows={};res.innerHTML=pcs.map(p=>`<div id="r_${btoa(unescape(encodeURIComponent(p))).replace(/=/g,'')}">⏳ ${esc(p)} …</div>`).join('');
 const el=p=>document.getElementById('r_'+btoa(unescape(encodeURIComponent(p))).replace(/=/g,''));
 const left=new Set(pcs);
 for(let i=0;i<180&&left.size;i++){await sleep(i<20?400:1500);
  for(const p of [...left]){const k=await jget('/ui/pc/'+encodeURIComponent(p)+'/ack/'+d.ids[p]);
   if(k.id){left.delete(p);el(p).innerHTML=(k.ok?'✔ ':'✖ ')+esc(p)+' - '+esc(k.msg||'')}}}
 for(const p of left)el(p).innerHTML='⏳ '+esc(p)+' - waiting (it gets the file when it comes online)';
 $('sgo').disabled=false; if(NAME&&pcs.includes(NAME))tick()}
// ---- status
async function tick(){if(!NAME)return;try{S=Object.assign(S,await jget(B+'/state?quick=1'))}catch(e){return}
 const st=S.online?S.state:'offline';$('badge').innerHTML=`<span class="dot ${st}"></span>${esc(st)}`;
 $('ver').textContent=S.version?'KeyPresser '+S.version:'';fillSel()}
// ================================================== 🧩 Steps view
let VIEW='json', P=null, SQ=0, OPEN={}, syncT=null;
const ACTS=["Continue","Go to step","Next loop","Stop","Next sequence","Go to sequence","Run sequence & return","Open project"];
const IFOPS=["=","≠",">","<","≥","≤","contains","🎲 chance %"];
function readyText(st){return (st.ready||[]).map(r=>r.words+' => '+(r.replies||[]).join(' || ')).concat((st.ready_default||[]).length?['* => '+st.ready_default.join(' || ')]:[]).join('\n')}
function readyParse(t){const R=[],D=[];String(t||'').split('\n').forEach((l,n)=>{l=l.trim();if(!l||l[0]=='#')return;
 const i=l.indexOf('=>');if(i<0)throw new Error('ready replies line '+(n+1)+': write  words => reply');
 const w=l.slice(0,i).trim(),rs=l.slice(i+2).split('||').map(x=>x.trim()).filter(Boolean);
 if(!rs.length)throw new Error('ready replies line '+(n+1)+': no reply after =>');
 if(w=='*')D.push(...rs);else if(!w)throw new Error('ready replies line '+(n+1)+': words before =>');else R.push({words:w,replies:rs})});return [R,D]}
function readyV(path,ta){const st=stepAt(path);let r;try{r=readyParse(ta.value);ta.style.borderColor=''}catch(e){ta.style.borderColor='#e11d48';ta.title=e.message;return}
 const [R,D]=r;if(R.length)st.ready=R;else delete st.ready;if(D.length)st.ready_default=D;else delete st.ready_default;
 if(R.length||D.length)st.ready_mode=st.ready_mode||'fallback';else delete st.ready_mode;sync()}
const TYPES=[['click','🖱 Click'],['key','⌨ Key'],['link','🔗 Link'],['wait','⏱ Wait'],['read','🔍 Read'],['find','🎯 Find & click'],
 ['count','🔢 Count'],['paste','📋 Paste'],['group','🗂 Group'],['set','🧮 Set var'],['if','🔀 If var'],['ai','🤖 AI reply']];
function DEF(t){return JSON.parse(JSON.stringify(({
 click:{x:0,y:0,button:'Left',times:1,tmin:0.5,tmax:1,amin:0,amax:2},
 key:{key:'Right Arrow (next)',times:1,tmin:0.5,tmax:1,amin:0,amax:2},
 link:{url:'https://mail.google.com/mail/u/0/#inbox',browser:'',profile_dir:'',profile_name:'',maximize:true,new_window:false,private:false,amin:3,amax:5},
 wait:{amin:2,amax:2},
 read:{x:600,y:400,aw:300,ah:60,method:'auto',mmode:'contains',pattern:'',op:'>',num:0,allw:false,save_as:'',timeout:0,on_yes:'Continue',on_no:'Stop',amin:0,amax:1},
 find:{keyword:'',fmode:'contains',whole:true,x:600,y:400,aw:600,ah:400,method:'auto',which:'first',n:1,nx:0,ny:0,near:'',button:'Left',dx:0,dy:0,timeout:0,on_yes:'Continue',on_no:'Stop',amin:0,amax:1},
 count:{by:'count',keyword:'',fmode:'contains',whole:true,x:600,y:400,aw:600,ah:400,method:'auto',save_as:'count',use:'save',use_step:1,use_seq:'',use_n:'',op:'any',num:0,timeout:0,on_yes:'Continue',on_no:'Stop',amin:0,amax:1},
 paste:{click_first:false,cx:0,cy:0,source:'fixed',text:'',x:600,y:400,aw:300,ah:60,method:'auto',pmode:'contains',pairs:[{find:'',paste:''}],nomatch:'default',default:'',enter:false,how:'paste',amin:0,amax:1},
 group:{steps:[],times:1,tmin:0.5,tmax:1,amin:0,amax:1},
 set:{var:'',op_set:'+',value:'1',keep:false,amin:0,amax:0},
 if:{var:'',op:'=',value:'',on_yes:'Continue',on_no:'Continue',amin:0,amax:0},
 ai:{ai_src:'box',ai_text:'{read}',prompt:'',min_words:10,save_as:'reply',x:600,y:400,aw:600,ah:300,on_yes:'Continue',on_no:'Stop',amin:0,amax:1}
})[t]||{}))}
// ---- gmail link helpers (same rules as the app)
const GF={'Spam':'in:spam','Inbox':'in:inbox','All mail':'','Everywhere':'in:anywhere','Sent':'in:sent','Trash':'in:trash'};
const GC={'Any tab':'','Primary':'category:primary','Promotions':'category:promotions','Social':'category:social','Updates':'category:updates','Forums':'category:forums'};
const GL={'Unread':'is:unread','Read':'is:read','Starred':'is:starred','Important':'is:important','Has attachment':'has:attachment'};
function gParse(url){const r={acc:'0',folder:'Spam',cat:'Any tab',flags:[],words:'',any:true,sender:false,days:0};
  if(!/mail\.google\.com/.test(url||''))return r;let m=url.match(/\/mail\/u\/(\d+|\{\w+\})/);if(m)r.acc=m[1];
  m=url.match(/authuser=([^&#]+)/);if(m)r.acc=decodeURIComponent(m[1]);r.folder='All mail';
  m=url.match(/#search\/(.*)$/);let q=m?decodeURIComponent(m[1].replace(/\+/g,' ')):'';
  const take=(map,key,multi)=>{for(const [n,op] of Object.entries(map)){if(op&&new RegExp('(^|\\s)'+op.replace(/[:]/g,'\\:')+'(?=\\s|$)').test(q)){if(multi)r[key].push(n);else r[key]=n;q=q.replace(op,' ')}}};
  take(GF,'folder');take(GC,'cat');take(GL,'flags',true);
  m=q.match(/newer_than:(\d+)d/);if(m){r.days=+m[1];q=q.replace(m[0],' ')}q=q.trim();
  if(q.startsWith('from:')){r.sender=true;q=q.slice(5)}
  if(/^\{[A-Za-z_]\w*\}$/.test(q)){}       /* 📋 a saved list */
  else if(/^\{.*\}$/.test(q))q=q.slice(1,-1);else if(q.split(/\s+/).length>1)r.any=false;
  r.words=(q.match(/"[^"]+"|\S+/g)||[]).map(w=>w.replace(/"/g,'')).join('\n');return r}
function gQuery(g){const ws=g.words.split(/[\n,;]+/).map(w=>w.trim()).filter(Boolean).map(w=>w.includes(' ')?`"${w}"`:w);
  const p=[];if(GF[g.folder])p.push(GF[g.folder]);if(GC[g.cat])p.push(GC[g.cat]);for(const f of g.flags)p.push(GL[f]);
  if(ws.length){if(g.sender)p.push('from:'+(ws.length>1?'{'+ws.join(' ')+'}':ws[0]));else if(ws.length>1&&g.any)p.push('{'+ws.join(' ')+'}');else p.push(...ws)}
  if(+g.days)p.push('newer_than:'+(+g.days)+'d');return p.join(' ')}
function gUrl(g){const q=gQuery(g);const h=(q?'#search/'+encodeURIComponent(q).replace(/%20/g,'+'):'#inbox').replace(/%7B([A-Za-z_]\w*)%7D/g,'{$1}');const a=String(g.acc||'0').trim();
  if(/^\{\w+\}$/.test(a))return `https://mail.google.com/mail/u/${a}/${h}`;
  if(a.includes('@'))return 'https://mail.google.com/mail/u/?authuser='+encodeURIComponent(a).replace('%40','@')+h;
  return `https://mail.google.com/mail/u/${parseInt(a)||0}/${h}`}
// ---- readable text of a step (like the app)
const fmt=v=>{const n=+v;return isNaN(n)?String(v):String(Math.round(n*100)/100)};
function actT(st,ok){const s=ok?'yes':'no',a=st['on_'+s]||(ok?'Continue':'Stop'),sp=st[s+'_set'];
 let t={'Go to step':'go to step '+(st[s+'_step']||1),'Go to sequence':'go to “'+(st[s+'_seq']||'?')+'”',
  'Run sequence & return':'run “'+(st[s+'_seq']||'?')+'” & come back','Open project':'open project “'+(st[s+'_project']||'?')+'”'}[a]||a.toLowerCase();
 if(sp&&sp.var)t=setT2(sp)+', then '+t;return t}
function setT2(sp){const o=sp.op||'=',v=sp.value;return o=='+'?(String(v)=='1'?sp.var+'++':sp.var+' + '+v):o=='-'?(String(v)=='1'?sp.var+'--':sp.var+' - '+v):sp.var+' = '+v}
function desc(st){const t=st.type,br=()=>' → ✔ '+actT(st,true)+' / ✖ '+actT(st,false);let d;
 if(t=='click')d=`🖱 ${st.button||'Left'} click (${st.x}, ${st.y})`;
 else if(t=='key')d='⌨ '+(st.key||'');
 else if(t=='link'){d='🔗 '+(st.url||'');if(/mail\.google\.com/.test(st.url||'')){const g=gParse(st.url);d='✉ Gmail u/'+g.acc+' · '+(gQuery(g)||'inbox')}
   if(st.browser)d+='  ('+st.browser+(st.profile_name?' · '+st.profile_name:'')+')'}
 else if(t=='airplane')return '✈ Airplane mode on '+fmt(st.secs||20)+' s, then off · wait for internet up to '+fmt(st.wait_net||60)+' s';
 else if(t=='swipe')d=`👉 Swipe (${st.x}, ${st.y}) → (${st.x2}, ${st.y2})`;
 else if(t=='app')d='📱 Open app '+(st.app_label||st.pkg||'');
 else if(t=='wait')return '⏱ Wait '+fmt(st.amin||0)+(+st.amax!=+st.amin?'–'+fmt(st.amax):'')+' s';
 else if(t=='read')return `🔍 Read ${st.mmode||'contains'} `+(st.mmode=='number'?(st.op||'=')+' '+fmt(st.num||0):'“'+(st.pattern||'')+'”')+br()+(st.save_as?' · 📥 '+st.save_as:'');
 else if(t=='find'){const ch=+(st.chance==null?100:st.chance);let w=st.which||'first';if(w=='number')w='#'+(st.n||1);if(w=='next to word')w='next to “'+(st.near||'')+'”';
   if(st.look=='picture')return '🎯 Find & click'+(ch<100?' (🎲 '+fmt(ch)+'%)':'')+`: 🖼 picture ${st.img_w||'?'}×${st.img_h||'?'} ≥ ${fmt(st.conf||85)}%`+(st.scales?' (any size)':'')+` · ${w}`+br();
   return '🎯 Find & click'+(ch<100?' (🎲 '+fmt(ch)+'%)':'')+`: ${st.fmode||'contains'} “${st.keyword||''}”`+(st.not_kw?` but not “${st.not_kw}”`:'')+` · ${w}`+br()}
 else if(t=='count'){const nm=st.save_as||'count';return `🔢 ${nm} = `+(st.by=='read'?'read number':'count “'+(st.keyword||'')+'”')+
   ({step:` · run step ${st.use_step||1} × ${st.use_n||nm}`,seq:` · run “${st.use_seq||'?'}” × ${st.use_n||nm}`}[st.use]||'')+
   ((st.op||'any')=='any'?'':` · if ${nm} ${st.op} ${fmt(st.num||0)}`)+br()}
 else if(t=='paste'){d=st.source=='ocr'?`📋 Paste by reading: ${(st.pairs||[]).length} pair(s)`:'📋 Paste “'+String(st.text||'').replace(/\n/g,' ⏎ ').slice(0,50)+'”';if(st.enter)d+=' + Enter';return d}
 else if(t=='group'){const n=(st.steps||[]).length;d=`🗂 Group (${n} sub-step${n==1?'':'s'})`;if(st.foreach)d+=' · 🔁 for each '+st.foreach;if(st.accounts&&st.accounts.length)d+=' · 👥 '+st.accounts.length+' accounts';if(st.chance!=null&&+st.chance<100)d+=' · 🎲 runs '+fmt(st.chance)+'% of the time'}
 else if(t=='set'){const o=st.op_set||'=';d='🧮 '+(o=='formula'?st.var+' = '+st.value:setT2({var:st.var,op:o,value:st.value}));if(st.keep)d+=' (kept)';return d}
 else if(t=='if')return (st.op=='🎲 chance %'?`🔀 If 🎲 ${st.value||50}% chance`:`🔀 If ${st.var||'?'} ${st.op||'='} ${st.value||''}`)+br();
 else if(t=='ai'){const src=({whole:'whole screen',text:st.ai_text||''}[st.ai_src]||'screen box'),n=(st.ready||[]).length,rm=(n||(st.ready_default||[]).length)?(st.ready_mode||'fallback'):'';
  return '🤖 '+({only:`💬 ready replies (${n} rules) from `,first:`💬 ready replies (${n}) or AI from `,fallback:'AI reply from '}[rm]||'AI reply from ')+src+(rm=='fallback'?` (💬 ${n} ready if it fails)`:'')+` → {${st.save_as||'reply'}}`+br()}
 else return '❓ '+t;
 const n=st.times_expr||st.times||1;if(['click','key','group'].includes(t)&&(st.times_expr||n>1))d+=` × ${n}`;return d}
// ---- switch views / sync with the JSON
function isProject(v){return v&&typeof v=='object'&&Array.isArray(v.seqs)}
function view(v,keep){
 if(v=='steps'){let o=null;try{o=JSON.parse(getT())}catch(e){check(true);return}
  if(!isProject(o)){if(VIEW!='json')view('json',1);msg('🧩 Steps works for project files (they have “seqs”). This file is '+(cur=='keypresser_settings.json'?'the settings - use 📝 JSON':'not a project')+'.','bad');VIEW='json';return}
  P=o;if(SQ>=P.seqs.length)SQ=0}
 VIEW=v;$('wrap').style.display=v=='json'?'':'none';$('stepsview').style.display=v=='steps'?'':'none';
 $('vjson').classList.toggle('on',v=='json');$('vsteps').classList.toggle('on',v=='steps');
 if(v=='json'&&cm)setTimeout(()=>cm.refresh(),0);if(v=='steps')drawSteps();if(!keep)localStorage.kpView=v}
function sync(now){clearTimeout(syncT);const go=()=>{const t=JSON.stringify(P,null,1);if(cm){const sc=cm.getScrollInfo();cm.setValue(t);cm.scrollTo(sc.left,sc.top)}else $('plain').value=t;dirty()};
 if(now)go();else syncT=setTimeout(go,250)}
function afterLoad(){OPEN={};SQ=0;let o=null;try{o=JSON.parse(getT())}catch(e){}
 if(localStorage.kpView=='steps'&&isProject(o))view('steps',1);else if(VIEW=='steps')view('json',1)}
// ---- model helpers (path = [i, j, ...] inside the open sequence)
function listAt(path){let L=P.seqs[SQ].steps;for(const i of path)L=L[i].steps=L[i].steps||[];return L}
function stepAt(path){return listAt(path.slice(0,-1))[path[path.length-1]]}
const pk=p=>p.join('.');
function V(path,key,val,redraw){const st=stepAt(path);if(val===undefined||val===null||(val===''&&key!='text'&&key!='keyword'&&key!='pattern'))delete st[key];else st[key]=val;sync();if(redraw)drawSteps()}
function VN(path,key,val){const n=parseFloat(val);V(path,key,isNaN(n)?0:n)}
function mv(path,d){const L=listAt(path.slice(0,-1)),i=path[path.length-1],j=i+d;if(j<0||j>=L.length)return;[L[i],L[j]]=[L[j],L[i]];
 const o=OPEN[pk(path)];delete OPEN[pk(path)];const np=path.slice(0,-1).concat([j]);if(o)OPEN[pk(np)]=1;sync(true);drawSteps()}
function dup(path){const L=listAt(path.slice(0,-1)),i=path[path.length-1];L.splice(i+1,0,JSON.parse(JSON.stringify(L[i])));OPEN={};sync(true);drawSteps()}
function del(path){const st=stepAt(path);if(!confirm('Delete step '+path.map(x=>x+1).join('.')+(st.name?' “'+st.name+'”':'')+'?'))return;
 listAt(path.slice(0,-1)).splice(path[path.length-1],1);OPEN={};sync(true);drawSteps()}
function addStep(path){const t=$('nt_'+pk(path)).value;const L=listAt(path);L.push(Object.assign({type:t,name:''},DEF(t)));
 OPEN={};OPEN[pk(path.concat([L.length-1]))]=1;sync(true);drawSteps()}
function tgl(path){const k=pk(path);if(OPEN[k])delete OPEN[k];else OPEN[k]=1;drawSteps()}
function seqV(key,val,redraw){const q=P.seqs[SQ];if(val===''||val==null)delete q[key];else q[key]=val;sync();if(redraw)drawSteps()}
function seqAdd(){P.seqs.push({name:'Sequence '+(P.seqs.length+1),loops:'0',steps:[]});SQ=P.seqs.length-1;OPEN={};sync(true);drawSteps()}
function seqDel(){if(P.seqs.length<2){alert('A project needs at least one sequence');return}
 if(!confirm('Delete the sequence “'+P.seqs[SQ].name+'” and all its steps?'))return;P.seqs.splice(SQ,1);SQ=0;P.cur=0;OPEN={};sync(true);drawSteps()}
function pvarV(oldk,k,v){P.pvars=P.pvars||{};const o={};for(const [a,b] of Object.entries(P.pvars)){if(a==oldk){if(k)o[k]=v}else o[a]=b}if(oldk==null&&k)o[k]=v;P.pvars=o;sync()}
// ---- form pieces
const A=s=>esc(s==null?'':String(s));
const pj=p=>JSON.stringify(p);
function fT(path,key,label,ph,wide){const st=stepAt(path);return `<label class=sf><span>${label}</span><input class="${wide?'w':''}" value="${A(st[key])}" placeholder="${A(ph||'')}" oninput='V(${pj(path)},"${key}",this.value)'></label>`}
function fA(path,key,label,ph){const st=stepAt(path);return `<label class="sf full"><span>${label}</span><textarea rows=3 placeholder="${A(ph||'')}" oninput='V(${pj(path)},"${key}",this.value)'>${A(st[key])}</textarea></label>`}
function fN(path,key,label,w){const st=stepAt(path);return `<label class=sf><span>${label}</span><input type=number step=any style="width:${w||90}px" value="${A(st[key]==null?'':st[key])}" oninput='VN(${pj(path)},"${key}",this.value)'></label>`}
function fS(path,key,label,opts,def){const st=stepAt(path);const cv=st[key]==null?(def||''):String(st[key]);
 const os=opts.map(o=>Array.isArray(o)?o:[o,o]);if(!os.some(o=>String(o[0])==cv))os.push([cv,cv]);
 return `<label class=sf><span>${label}</span><select onchange='V(${pj(path)},"${key}",this.value,true)'>${os.map(([v,t])=>`<option value="${A(v)}" ${String(v)==cv?'selected':''}>${A(t)}</option>`).join('')}</select></label>`}
function fC(path,key,label){const st=stepAt(path);return `<label class="sf ck"><input type=checkbox ${st[key]?'checked':''} onchange='V(${pj(path)},"${key}",this.checked,true)'> ${label}</label>`}
function row(...x){return `<div class=srow>${x.join('')}</div>`}
function sec(t,body){return `<div class=ssec><b>${t}</b>${body}</div>`}
function seqNames(){return P.seqs.map(q=>q.name)}
function branch(path){const st=stepAt(path);const t=st.type;let h='';
 for(const [s,title] of [['yes',t=='find'?'✔ If found':t=='ai'?'✔ If the AI replied':'✔ If yes'],['no',t=='find'?'✖ If not found':t=='ai'?'✖ If it failed':'✖ If not']]){
  const a=st['on_'+s]||(s=='yes'?'Continue':'Stop');let ex='';
  if(a=='Go to step')ex=fN(path,s+'_step','Step number',80);
  if(a=='Go to sequence'||a=='Run sequence & return')ex=fS(path,s+'_seq','Sequence',seqNames());
  if(a=='Open project')ex=fT(path,s+'_project','Project name');
  const sp=st[s+'_set']||{};
  h+=`<div class="br ${s}"><b>${title}</b>${row(fS(path,'on_'+s,'Then',ACTS,s=='yes'?'Continue':'Stop'),ex)}
   ${row(`<label class=sf><span>🧮 and change variable</span><input style="width:110px" value="${A(sp.var)}" placeholder="(none)" oninput='brV(${pj(path)},"${s}","var",this.value)'></label>`,
   `<label class=sf><span>how</span><select onchange='brV(${pj(path)},"${s}","op",this.value)'>${[['+','➕ add'],['-','➖ subtract'],['=','= set to'],['formula','🧮 formula']].map(([v,tt])=>`<option value="${v}" ${(sp.op||'+')==v?'selected':''}>${tt}</option>`).join('')}</select></label>`,
   `<label class=sf><span>value</span><input style="width:90px" value="${A(sp.value==null?'1':sp.value)}" oninput='brV(${pj(path)},"${s}","value",this.value)'></label>`)}</div>`}
 return sec('➡ What happens next',h)}
function brV(path,side,k,v){const st=stepAt(path);const sp=st[side+'_set']=st[side+'_set']||{op:'+',value:'1'};sp[k]=v;if(!sp.var)delete st[side+'_set'];sync()}
function gmailUI(path){const st=stepAt(path);const g=gParse(st.url||'');const id='g_'+pk(path).replace(/\./g,'_');
 const flags=Object.keys(GL).map(f=>`<label class="sf ck"><input type=checkbox data-gf="${f}" ${g.flags.includes(f)?'checked':''} onchange="gUpd('${id}',${A(pj(path))})"> ${f}</label>`).join('');
 return `<div class=gm id="${id}"><b>✉ Gmail search</b> <span class=muted>(changes the link above)</span>
  ${row(`<label class=sf><span>Account</span><input data-g=acc style="width:110px" value="${A(g.acc)}" placeholder="0, 1, {user} or email" oninput="gUpd('${id}',${A(pj(path))})"></label>`,
   `<label class=sf><span>Folder</span><select data-g=folder onchange="gUpd('${id}',${A(pj(path))})">${Object.keys(GF).map(o=>`<option ${o==g.folder?'selected':''}>${o}</option>`).join('')}</select></label>`,
   `<label class=sf><span>Tab</span><select data-g=cat onchange="gUpd('${id}',${A(pj(path))})">${Object.keys(GC).map(o=>`<option ${o==g.cat?'selected':''}>${o}</option>`).join('')}</select></label>`,
   `<label class=sf><span>Last … days (0 = any)</span><input data-g=days type=number style="width:80px" value="${g.days}" oninput="gUpd('${id}',${A(pj(path))})"></label>`)}
  <div class=srow>${flags}</div>
  <label class="sf full"><span>Words / domains - one per line, or {domains} = a saved list (a variable - 🌐 global or this project)</span><textarea data-g=words rows=4 oninput="gUpd('${id}',${A(pj(path))})">${A(g.words)}</textarea></label>
  <div class=srow>${Object.entries(Object.assign({},P&&P.gvars_all||{},P&&P.pvars||{})).filter(([k,v])=>/[\n,;|]/.test(String(v))).map(([k,v])=>`<button onclick="(function(b){const t=b.closest('.gm').querySelector('[data-g=words]');t.value='{${k}}';t.dispatchEvent(new Event('input'))})(this)">📋 {${A(k)}}</button>`).join('')}</div>
  ${row(`<label class=sf><span>Find mail with</span><select data-g=any onchange="gUpd('${id}',${A(pj(path))})"><option value=1 ${g.any?'selected':''}>Any of them (OR)</option><option value=0 ${g.any?'':'selected'}>All of them (AND)</option></select></label>`,
   `<label class=sf><span>Search in</span><select data-g=sender onchange="gUpd('${id}',${A(pj(path))})"><option value=0 ${g.sender?'':'selected'}>Anywhere in the mail</option><option value=1 ${g.sender?'selected':''}>Sender only</option></select></label>`)}
  <div class="gq mono" data-gq>${A(gQuery(g)||'(inbox)')}</div></div>`}
function gUpd(id,path){const el=document.getElementById(id);const q=s=>el.querySelector(s);
 const g={acc:q('[data-g=acc]').value||'0',folder:q('[data-g=folder]').value,cat:q('[data-g=cat]').value,days:+q('[data-g=days]').value||0,
  words:q('[data-g=words]').value,any:q('[data-g=any]').value=='1',sender:q('[data-g=sender]').value=='1',
  flags:[...el.querySelectorAll('[data-gf]')].filter(c=>c.checked).map(c=>c.dataset.gf)};
 const u=gUrl(g);stepAt(path).url=u;q('[data-gq]').textContent=gQuery(g)||'(inbox)';
 const ui=document.getElementById('url_'+pk(path).replace(/\./g,'_'));if(ui)ui.value=u;
 const d=document.getElementById('d_'+pk(path).replace(/\./g,'_'));if(d)d.textContent=desc(stepAt(path));sync()}
function form(path){const st=stepAt(path),t=st.type;let h='';
 h+=row(fT(path,'name','Name','(optional)'),fN(path,'amin','Wait after (sec) from',70),fN(path,'amax','to',70),
  `<label class="sf ck"><input type=checkbox ${st.run=='once'?'checked':''} onchange='V(${pj(path)},"run",this.checked?"once":undefined,true)'> Only in the first loop</label>`);
 if(t=='click')h+=sec('🖱 Click',row(fN(path,'x','X'),fN(path,'y','Y'),fS(path,'button','Button',['Left','Right','Double'],'Left'),fT(path,'times_expr','Times (number or formula)',String(st.times||1)),fN(path,'tmin','gap from',60),fN(path,'tmax','to',60)));
 if(t=='key')h+=sec('⌨ Key',row(fT(path,'key','Key or combo','j · shift+j · ctrl+enter · F5 · Right Arrow (next)',1),fT(path,'times_expr','Times',String(st.times||1)),fN(path,'tmin','gap from',60),fN(path,'tmax','to',60)));
 if(t=='link'){h+=sec('🔗 Link',`<label class="sf full"><span>Link</span><textarea id="url_${pk(path).replace(/\./g,'_')}" rows=2 oninput='V(${pj(path)},"url",this.value)' onchange='drawSteps()'>${A(st.url)}</textarea></label>`
   +(/mail\.google\.com/.test(st.url||'')?gmailUI(path):`<button onclick='V(${pj(path)},"url","https://mail.google.com/mail/u/0/#search/in%3Aspam",true)'>✉ Make it a Gmail search</button>`)
   +row(fS(path,'browser','Browser',[['','Default browser'],'Chrome','Edge','{browser}']),fT(path,'profile_name','Profile name','Work'),fT(path,'profile_dir','Profile folder','Profile 2 or {profile}'),fC(path,'maximize','Maximized'),fC(path,'new_window','New window'),fC(path,'private','Incognito')))}
 if(t=='read'){h+=sec('🔍 Read',row(fS(path,'mmode','It matches if',[['contains','Contains'],['equals','Equals'],['regex','Regex'],['number','Number']],'contains'),
   st.mmode=='number'?fS(path,'op','The number is',['>','<','=','≥','≤'],'>')+fN(path,'num','Number'):fT(path,'pattern','Word or phrase (a | b | c = any)','',1),
   st.mmode!='number'&&st.mmode!='regex'?fC(path,'allw','All of the words (not any)'):'',fT(path,'save_as','Save the number as','n'),fN(path,'timeout','Keep trying (sec)',70))
   +row(fN(path,'x','Box X'),fN(path,'y','Y'),fN(path,'aw','Width'),fN(path,'ah','Height'),fS(path,'method','Read with',[['auto','Auto'],['uia','Text (UIA)'],['ocr','OCR']],'auto')))+branch(path)}
 if(t=='find'){const pic=st.look=='picture';h+=sec('🎯 Look for',row(fS(path,'look','Look for',[['','🔤 Words'],['picture','🖼 Picture']],'')))
   +(pic?sec('🖼 The picture to find',row(st.img?`<img src="data:image/png;base64,${st.img}" style="max-width:240px;max-height:150px;border:2px solid #e2e8f0;border-radius:8px;background:#fff;image-rendering:pixelated"> <span class=muted>${st.img_w||'?'}×${st.img_h||'?'} px</span>`:'<span class=muted>No picture yet - cut it in the app on the PC (✂ Cut it from the screen).</span>',
      fN(path,'conf','Match at least %',70),fC(path,'scales','Also find it bigger / smaller')))
   :sec('🎯 Find this word / button',row(fT(path,'keyword','Word(s) - a | b | c = any of them','Accept | OK | Yes',1),fS(path,'fmode','Match',[['contains','Contains'],['equals','Equals'],['regex','Regex']],'contains'))
   +row(fT(path,'not_kw','✖ But not - skip a match that has these words','Leave site | Cancel',1))))
   +sec('🖱 Click',row(fN(path,'chance','🎲 Click chance %',70),fS(path,'which','If more than one',[['first','First'],['last','Last'],['number','Number'],['nearest','Nearest to spot'],['next to word','Next to word'],['random','Random (new each time)']],'first'),
    st.which=='number'?fN(path,'n','Which number',60):'',st.which=='next to word'?fT(path,'near','Next to the word'):'',fS(path,'button','Click',[['Left','Left'],['Right','Right'],['Double','Double'],['None','No click (just check)']],'Left'),fN(path,'dx','Move X',60),fN(path,'dy','Move Y',60),fN(path,'timeout','Keep trying (sec)',70))
   +row(fC(path,'whole','Search the whole screen'),st.whole?'':fN(path,'x','Box X')+fN(path,'y','Y')+fN(path,'aw','Width')+fN(path,'ah','Height'),pic?'':fS(path,'method','Read with',[['auto','Auto'],['uia','Text (UIA)'],['ocr','OCR']],'auto')))+branch(path)}
 if(t=='count'){h+=sec('🔢 Count',row(fS(path,'by','Get the number by',[['count','Counting a word'],['read','Reading the number']],'count'),
   st.by!='read'?fT(path,'keyword','Word to count (a | b = both)','',1)+fS(path,'fmode','Match',[['contains','Contains'],['equals','Equals'],['regex','Regex']],'contains'):'',fT(path,'save_as','Save it as','count'))
   +row(fS(path,'use','Use it',[['save','Just save it'],['step','Run a step N times'],['seq','Run a sequence N times']],'save'),st.use=='step'?fN(path,'use_step','Step',60):'',st.use=='seq'?fS(path,'use_seq','Sequence',seqNames()):'',
    st.use&&st.use!='save'?fT(path,'use_n','N =','count  or  round(count*40/100)',1):'',fS(path,'op','Check',['any','=','>','<','≥','≤'],'any'),(st.op&&st.op!='any')?fN(path,'num','Number'):'')
   +row(fC(path,'whole','Whole screen'),st.whole?'':fN(path,'x','Box X')+fN(path,'y','Y')+fN(path,'aw','Width')+fN(path,'ah','Height'),fN(path,'timeout','Keep trying (sec)',70)))+branch(path)}
 if(t=='paste'){let src='';if(st.source=='ocr'){src=row(fS(path,'pmode','Match',[['contains','Contains'],['equals','Equals'],['regex','Regex']],'contains'),fS(path,'nomatch','No match',[['default','Paste default'],['skip','Skip'],['stop','Stop']],'default'),fT(path,'default','Default text'))
   +(st.pairs||[]).map((p,k)=>`<div class=srow><input value="${A(p.find)}" placeholder="if the screen has" oninput='pairV(${pj(path)},${k},"find",this.value)'> → <input value="${A(p.paste)}" placeholder="paste this" oninput='pairV(${pj(path)},${k},"paste",this.value)'><button onclick='pairDel(${pj(path)},${k})'>✖</button></div>`).join('')
   +`<button onclick='pairAdd(${pj(path)})'>＋ Add pair</button>`}else src=fA(path,'text','Text to paste','{reply} {user} {read} work here');
  h+=sec('📋 Paste',row(fS(path,'source','What',[['fixed','Fixed text'],['ocr','Pick by reading the screen']],'fixed'),fS(path,'how','How',[['paste','Paste'],['type','Type letters']],'paste'),fC(path,'enter','Press Enter after'),fC(path,'click_first','Click a spot first'),st.click_first?fN(path,'cx','X')+fN(path,'cy','Y'):'')+src)}
 if(t=='group')h+=sec('🗂 Group',row(fT(path,'times_expr','Times (number or formula)',String(st.times||1)),fN(path,'tmin','gap from',60),fN(path,'tmax','to',60),fT(path,'foreach','🔁 Repeat for each value of variable','(off) e.g. user'))
   +row(fN(path,'chance','🎲 Run it … % of the time (100 = always)',80))
   +((st.accounts||[]).length?`<div class=muted>👥 Runs for each of ${st.accounts.length} accounts (change the list in the app)</div>`:''));
 if(t=='set')h+=sec('🧮 Set a variable',row(fT(path,'var','Variable','user'),fS(path,'op_set','How',[['=','= Set to'],['+','➕ Add'],['-','➖ Subtract'],['formula','🧮 Formula']],'+'),fT(path,'value','Value','1'),fC(path,'keep','Keep it (save for next time)')));
 if(t=='if')h+=sec('🔀 If a variable',row(st.op=='🎲 chance %'?'':fT(path,'var','Variable','user'),fS(path,'op','is',IFOPS,'='),fT(path,'value',st.op=='🎲 chance %'?'Yes … % of the time':'Value',st.op=='🎲 chance %'?'50':'10'),))+branch(path);
 if(t=='ai'){h+=sec('🤖 AI reply',row(fS(path,'ai_src','Read from',[['box','Screen box'],['whole','Whole screen'],['text','Text / variable']],'box'),st.ai_src=='text'?fT(path,'ai_text','Text','{read}',1):'',fN(path,'min_words','At least words',70),fT(path,'save_as','Save the reply as','reply'),fT(path,'model','Model','(default)'))
   +(st.ai_src=='box'?row(fN(path,'x','Box X'),fN(path,'y','Y'),fN(path,'aw','Width'),fN(path,'ah','Height')):'')+fA(path,'prompt','Instructions for the AI (empty = the default one)'))
   +sec('💬 Ready replies (by words in the mail)',row(fS(path,'ready_mode','Use them',[['fallback','Only if the AI fails'],['first','Ready replies first, else AI'],['only','Ready replies only (no AI)']],'fallback'))
    +`<label class="sf full"><span>One rule per line: <b>words => reply</b> · a | b = any word · || = more replies (random) · <b>* =></b> = when nothing matches · {name} works</span>
    <textarea rows=5 placeholder="invoice | bill => Thanks, got the invoice. || Received, thank you!&#10;* => Thank you for your email." oninput='readyV(${pj(path)},this)'>${A(readyText(st))}</textarea></label>`)+branch(path)}
 h+=`<details class=raw><summary>{ } This step as JSON (any field)</summary><textarea rows=6 onchange='rawV(${pj(path)},this)'>${A(JSON.stringify(Object.fromEntries(Object.entries(st).filter(([k])=>k!='steps')),null,1))}</textarea>
  <div class=muted>Change it and click outside the box. Sub-steps are kept.</div></details>`;
 return `<div class=sform>${h}</div>`}
function pairV(path,k,f,v){stepAt(path).pairs[k][f]=v;sync()}
function pairAdd(path){const s=stepAt(path);(s.pairs=s.pairs||[]).push({find:'',paste:''});sync(true);drawSteps()}
function pairDel(path,k){stepAt(path).pairs.splice(k,1);sync(true);drawSteps()}
function rawV(path,ta){let o;try{o=JSON.parse(ta.value)}catch(e){alert('Not valid JSON: '+e.message);return}
 if(!o||typeof o!='object'||!o.type){alert('It must be { "type": … }');return}
 const L=listAt(path.slice(0,-1)),i=path[path.length-1];if(L[i].steps&&!o.steps)o.steps=L[i].steps;L[i]=o;sync(true);drawSteps()}
// ---- problems that would stop the step on the PC
function problems(){const out=[];if(!isProject(P))return out;
 P.seqs.forEach((q,si)=>{const walk=(L,pre)=>L.forEach((st,i)=>{const n=pre+(i+1),t=st.type,w=s=>out.push(`“${q.name}” step ${n}: ${s}`);
  if(!TYPES.some(x=>x[0]==t))w('unknown type “'+t+'”');
  if(t=='find'&&st.look!='picture'&&!String(st.keyword||'').trim())w('type the word to find');
  if(t=='find'&&st.look=='picture'&&!st.img)w('cut the picture on the PC first');
  if(t=='count'&&st.by!='read'&&!String(st.keyword||'').trim())w('type the word to count');
  if(['count','ai'].includes(t)&&!/^[A-Za-z_]\w*$/.test(st.save_as||''))w('“save as” must be one word, like count');
  if((t=='set'||(t=='if'&&st.op!='🎲 chance %'))&&!/^[A-Za-z_]\w*$/.test(st.var||''))w('the variable must be one word, like user');
  if(t=='if'&&st.op=='🎲 chance %'&&!(+st.value>=0&&+st.value<=100&&String(st.value).trim()!==''))w('🎲 chance: write a number from 0 to 100');
  if(t=='link'&&!String(st.url||'').trim())w('the link is empty');
  if(t=='key'&&!String(st.key||'').trim())w('choose a key');
  if(t=='group'){if(!(st.steps||[]).length)w('the group has no sub-steps');else walk(st.steps,n+'.')}
  if(['read','find','count','if','ai'].includes(t))for(const s of ['yes','no'])if(st['on_'+s]=='Open project'&&!st[s+'_project'])w('choose the project to open')});
  walk(q.steps||[],'')});return out}
// ---- draw
function card(st,path){const k=pk(path),open=!!OPEN[k],num=path.map(x=>x+1).join('.');
 const w=(st.type!='wait'&&(+st.amin||+st.amax))?`<span class=badge>then ${fmt(st.amin||0)}${+st.amax!=+st.amin?'–'+fmt(st.amax):''} s</span>`:'';
 let h=`<div class="scard ${open?'open':''} ${st.type}"><div class=shead onclick='tgl(${pj(path)})'><span class=snum>${num}</span>
  <span class=sbody>${st.name?`<b>${A(st.name)}</b><br>`:''}<span id="d_${k.replace(/\./g,'_')}">${A(desc(st))}</span> ${w}${st.run=='once'?'<span class="badge once">only first loop</span>':''}</span>
  <span class=sbtn onclick="event.stopPropagation()"><button title="Edit" onclick='tgl(${pj(path)})'>✏</button><button title="Up" onclick='mv(${pj(path)},-1)'>▲</button><button title="Down" onclick='mv(${pj(path)},1)'>▼</button><button title="Copy" onclick='dup(${pj(path)})'>⧉</button><button title="Copy to 📋 clipboard - paste it in any project" onclick='clipStep(${pj(path)})'>📋</button>${CLIP&&CLIP.steps.length?`<button title="📥 Paste ${A(clipLabel())} after this step" onclick='clipPaste(${pj(path)},1)'>📥</button>`:''}${NAME?`<button title="Run this ${st.type=='group'?'group':'step'} once on ${A(NAME)}" onclick='runOn(${pj(path)})'>▶</button>`:''}<button title="Delete" onclick='del(${pj(path)})'>🗑</button></span></div>`;
 if(open)h+=form(path);
 if(st.type=='group')h+=`<div class=subs>${(st.steps||[]).map((s,i)=>card(s,path.concat([i]))).join('')}${addRow(path)}</div>`;
 return h+'</div>'}
async function runOn(path){let L=P.seqs[SQ].steps,st=null;for(const i of path){st=L[i];L=(st&&st.steps)||[]}
 if(!st)return;msg('⏳ Running '+(st.type=='group'?'the group':'step')+' '+path.map(x=>x+1).join('.')+' on '+esc(NAME)+' …');
 const k=await pcCmd(NAME,'run_step',{step:st});msg((k.ok?'✔ ':'✖ ')+esc(k.msg||''),k.ok?'ok':'bad');
 if(k.ok&&k.id&&window.runWatch)runWatch(NAME,k.id,st.name||st.type)}
function addRow(path){return `<div class=addrow><select id="nt_${pk(path)}">${TYPES.map(([v,t])=>`<option value="${v}">${t}</option>`).join('')}</select><button onclick='addStep(${pj(path)})'>＋ Add ${path.length?'sub-step':'step'}</button>${CLIP&&CLIP.steps.length?`<button class=paste onclick='clipPaste(${pj(path)},0)'>📥 Paste ${A(clipLabel())} here</button>`:''}</div>`}
/* ---------- 📋 clipboard: copy steps / groups / sequences between projects (kept in this browser) */
let CLIP=null;try{CLIP=JSON.parse(localStorage.kpClip||'null')}catch(e){}
function clipLabel(){if(!CLIP)return '';const n=CLIP.steps.length;return CLIP.kind=='seq'?`sequence “${CLIP.name}” (${n} step${n==1?'':'s'})`:n==1?(CLIP.steps[0].name?'“'+CLIP.steps[0].name+'”':(CLIP.steps[0].type=='group'?'a group':'1 step')):n+' steps'}
function varsIn(x,out){out=out||new Set();if(typeof x=='string'){for(const m of x.matchAll(/\{([A-Za-z_]\w*)\}/g))out.add(m[1])}
 else if(Array.isArray(x))x.forEach(y=>varsIn(y,out));else if(x&&typeof x=='object'){Object.values(x).forEach(y=>varsIn(y,out));
  for(const k of ['var','save_as'])if(typeof x[k]=='string'&&x[k])out.add(x[k])}return out}
function clipSet(kind,steps,name,src,pv){const used=varsIn(steps),vars={};for(const k of used)if(pv&&k in pv)vars[k]=pv[k];
 CLIP={kind,steps:JSON.parse(JSON.stringify(steps)),name:name||'',from:src||'',vars,t:Date.now()};
 try{localStorage.kpClip=JSON.stringify(CLIP)}catch(e){alert('Too big to copy');CLIP=null;return}
 msg(`📋 Copied ${esc(clipLabel())}${src?' from '+esc(src):''} - now press <b>📥 Paste</b> where you want it (any project, any PC page)`,'ok');if(P)drawSteps()}
function srcName(){return (NAME?NAME+' · ':'')+(isLib(cur)?libName(cur):String(cur||'').replace(/^projects\//,'').replace(/\.json$/,''))}
function clipStep(path){const st=stepAt(path);clipSet('steps',[st],'',srcName(),P.pvars)}
function clipSeq(){const q=P.seqs[SQ];clipSet('seq',q.steps||[],q.name,srcName(),P.pvars);CLIP.seq=JSON.parse(JSON.stringify(q));localStorage.kpClip=JSON.stringify(CLIP)}
function clipClear(){CLIP=null;delete localStorage.kpClip;msg('📋 Clipboard empty');drawSteps()}
function addVars(){const add=[];P.pvars=P.pvars||{};for(const [k,v] of Object.entries(CLIP.vars||{}))if(!(k in P.pvars)){P.pvars[k]=v;add.push(k)}return add}
function clipPaste(path,after){if(!CLIP)return;let L,at;
 if(after){L=listAt(path.slice(0,-1));at=path[path.length-1]+1}else{L=listAt(path);at=L.length}
 if(path.length-(after?1:0)>=4&&CLIP.steps.some(x=>x.type=='group')){alert('Groups inside groups: too deep here');return}
 L.splice(at,0,...JSON.parse(JSON.stringify(CLIP.steps)));const add=addVars();OPEN={};sync(true);drawSteps();
 msg(`📥 Pasted ${esc(clipLabel())}${add.length?' · added variables: '+add.map(esc).join(', '):''} - press 💾 Save to keep it`,'ok')}
function clipPasteSeq(){if(!CLIP)return;const names=new Set(P.seqs.map(q=>q.name));let n=CLIP.name||'Sequence',k=2;const base=n;while(names.has(n))n=base+' '+(k++);
 const q=Object.assign({loops:'1'},CLIP.seq||{},{name:n,steps:JSON.parse(JSON.stringify(CLIP.steps))});
 if(q.then=='goto'&&!names.has(q.then_seq)){q.then='';delete q.then_seq}
 P.seqs.push(q);SQ=P.seqs.length-1;const add=addVars();OPEN={};sync(true);drawSteps();
 msg(`📥 Added sequence “${esc(n)}”${add.length?' · added variables: '+add.map(esc).join(', '):''} - press 💾 Save to keep it`,'ok')}
/* ---------- 📥 Import from another project / the library */
async function fileText(f){if(isLib(f)){const r=await jget('/ui/library/file?name='+encodeURIComponent(libName(f)));if(r.error)throw r.error;return r.text}
 const before=(await jget(B+'/file?path='+encodeURIComponent(f))).time||0;const k=await pcCmd(NAME,'get_file',{path:f});if(!k.ok)throw (k.msg||'failed');
 for(let i=0;i<40;i++){const r=await jget(B+'/file?path='+encodeURIComponent(f));if((r.time||0)>before)return r.text;await sleep(250)}throw 'the file did not arrive'}
function importDlg(){const L=allFiles().filter(f=>f!='keypresser_settings.json');
 dlg(`<h3>📥 Take steps from another project</h3><p class=muted>Pick a project (this PC or the 📚 library). Then take a whole sequence, or just the steps / groups you tick. They go to the 📋 clipboard - then press 📥 Paste where you want them.</p>
  <div class=srow><select id=imf style="flex:1">${L.map(f=>`<option value="${A(f)}" ${f==cur?'selected':''}>${A(label(f))}${f==cur?' (this one)':''}</option>`).join('')}</select><button onclick="importLoad()">Open</button></div>
  <div id=imbody class=imbody></div><div class=srow style="justify-content:flex-end"><button onclick="closeDlg()">Close</button></div>`);importLoad()}
let IMP=null;
async function importLoad(){const f=$('imf').value,b=$('imbody');b.innerHTML='<p class=muted>⏳ Loading…</p>';
 let o;try{o=f==cur?P:JSON.parse(await fileText(f))}catch(e){b.innerHTML='<p class=bad>✖ '+esc(e.message||e)+'</p>';return}
 if(!isProject(o)){b.innerHTML='<p class=bad>✖ This file is not a project</p>';return}
 IMP={o,name:(NAME?NAME+' · ':'')+(isLib(f)?libName(f):f.replace(/^projects\//,'').replace(/\.json$/,''))};
 const li=(L,pre)=>L.map((st,i)=>`<label class=imst style="margin-left:${pre.split('.').length*14-14}px"><input type=checkbox data-p="${pre}${i}"> <b>${pre}${i+1}</b> ${st.name?'<b>'+A(st.name)+'</b> · ':''}${A(desc(st)).slice(0,140)}</label>`
   +(st.type=='group'?li(st.steps||[],pre+i+'.'):'')).join('');
 b.innerHTML=o.seqs.map((q,si)=>`<div class=imseq><div class=srow style="align-items:center"><b style="flex:1">📂 ${A(q.name)} <small class=muted>${(q.steps||[]).length} steps</small></b>
   <button onclick="impSeq(${si})">📋 Take whole sequence</button><button onclick="impSteps(${si})">📋 Take ticked steps</button></div>
   <div id=ims${si}>${li(q.steps||[],'')||'<p class=muted>no steps</p>'}</div></div>`).join('')}
function impSeq(si){const q=IMP.o.seqs[si];clipSet('seq',q.steps||[],q.name,IMP.name,IMP.o.pvars);CLIP.seq=JSON.parse(JSON.stringify(q));localStorage.kpClip=JSON.stringify(CLIP);closeDlg();if(P)drawSteps()}
function impSteps(si){const q=IMP.o.seqs[si],ps=[...document.querySelectorAll('#ims'+si+' input:checked')].map(x=>x.dataset.p.split('.').map(Number));
 if(!ps.length){alert('Tick the steps or groups to take');return}
 /* a ticked group takes its sub-steps too - skip ticked sub-steps inside it */
 const keep=ps.filter(p=>!ps.some(o=>o.length<p.length&&o.every((v,i)=>v==p[i])));
 const take=keep.map(p=>{let L=q.steps,st;for(const i of p){st=L[i];L=st.steps||[]}return st});
 clipSet('steps',take,'',IMP.name,IMP.o.pvars);closeDlg();if(P)drawSteps()}
function drawSteps(){if(!P)return;const q=P.seqs[SQ];const pv=P.pvars||{};const pr=problems();
 const sy=$('stepsview').scrollTop;
 $('stepsview').innerHTML=`<div class=stabs>${P.seqs.map((s,i)=>`<button class="${i==SQ?'on':''}" onclick="SQ=${i};OPEN={};drawSteps()">📂 ${A(s.name)} <small>${(s.steps||[]).length}</small></button>`).join('')}<button onclick="seqAdd()">＋ Sequence</button><button onclick="importDlg()" title="Take steps, groups or sequences from another project or the library">📥 Import from…</button>${CLIP&&CLIP.kind=='seq'?`<button class=paste onclick="clipPasteSeq()">📥 Paste ${A(clipLabel())} as a new sequence</button>`:''}${CLIP?`<span class=clipinfo>📋 ${A(clipLabel())}${CLIP.from?' · from '+A(CLIP.from):''} <a href="#" onclick="clipClear();return false">✖</a></span>`:''}</div>
  <div class=sset>${row(`<label class=sf><span>Sequence name</span><input value="${A(q.name)}" oninput="seqV('name',this.value)" onchange="drawSteps()"></label>`,
   `<label class=sf><span>Repeat (0 = forever)</span><input type=number style="width:80px" value="${A(q.loops==null?'0':q.loops)}" oninput="seqV('loops',String(this.value||'0'))"></label>`,
   `<label class=sf><span>When finished</span><select onchange="seqV('then',this.value,true)">${[['','Stop'],['next','Next sequence'],['goto','Go to sequence'],['project','Open project']].map(([v,t])=>`<option value="${v}" ${(q.then||'')==v?'selected':''}>${t}</option>`).join('')}</select></label>`,
   q.then=='goto'?`<label class=sf><span>Sequence</span><select onchange="seqV('then_seq',this.value)">${seqNames().map(n=>`<option ${n==q.then_seq?'selected':''}>${A(n)}</option>`).join('')}</select></label>`:'',
   q.then=='project'?`<label class=sf><span>Project</span><input value="${A(q.then_project)}" oninput="seqV('then_project',this.value)"></label>`:'',
   `<button style="align-self:end" onclick="clipSeq()" title="Copy this whole sequence - paste it into any project">📋 Copy sequence</button>`,
   `<button style="align-self:end" onclick="seqDel()">🗑 Delete sequence</button>`)}
  <details ${Object.keys(pv).length?'':''}><summary>🏷 Project variables (${Object.keys(pv).length})</summary>
   ${Object.entries(pv).map(([k,v])=>`<div class=srow><input style="width:120px" value="${A(k)}" onchange="pvarV(${A(JSON.stringify(k))},this.value,this.nextElementSibling.value);drawSteps()"><input style="flex:1" value="${A(v)}" placeholder="0-10  or  a, b, c" oninput="pvarV(${A(JSON.stringify(k))},${A(JSON.stringify(k))},this.value)"><button onclick="pvarV(${A(JSON.stringify(k))},'','');drawSteps()">✖</button></div>`).join('')}
   <div class=srow><input id=nvk style="width:120px" placeholder="name"><input id=nvv style="flex:1" placeholder="value: 0-10  or  a, b, c"><button onclick="if($('nvk').value){pvarV(null,$('nvk').value.trim(),$('nvv').value);drawSteps()}">＋ Add</button></div></details></div>
  ${pr.length?`<div class=sprob>⚠ Fix before saving:<br>${pr.map(A).join('<br>')}</div>`:''}
  <div class=slist>${(q.steps||[]).map((st,i)=>card(st,[i])).join('')||'<div class=muted style="padding:12px">No steps yet.</div>'}${addRow([])}</div>`;
 $('stepsview').scrollTop=sy}

setupEditor();
Promise.all([tick(),libList()]).then(()=>{const h=decodeURIComponent(location.hash.slice(1));
 if(localStorage.kpView=='steps')VIEW='steps';
 if(h&&allFiles().includes(h)){setCur(h);load(true)}else if(!NAME&&!LIB.length)msg('📚 The library is empty - ⬆ Upload .json files (several at once is fine), or ➕ New. On a PC page use 📚 Copy to library.')});
setInterval(tick,3000);
</script></body></html>"""


GUEST_GONE = """<!doctype html><html><head><meta name=viewport
content="width=device-width,initial-scale=1"><title>Link ended</title></head>
<body style="font-family:Segoe UI,Arial;background:#0f172a;color:#e2e8f0;display:flex;
align-items:center;justify-content:center;height:100vh;margin:0;text-align:center">
<div><div style="font-size:48px">⏱</div><h2>This link has ended</h2>
<p style="color:#94a3b8">Ask for a new link if you still need to watch.</p></div></body></html>"""

SPC_HTML = r"""<!doctype html><html><head><meta name=viewport
content="width=device-width,initial-scale=1"><title>KeyPresser Server PC</title>
<style>""" + BASE_CSS + r"""
.k{margin:14px 0}.k h2{margin:0 0 6px;font-size:18px}.row2{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin:8px 0}
.ok{color:#166534}.bad{color:#b91c1c}.old{color:#b45309}code{background:#f1f5f9;padding:3px 6px;border-radius:6px;word-break:break-all}
.chip{display:inline-block;background:#eef2ff;color:#3730a3;border-radius:99px;padding:3px 10px;margin:2px;font-size:13px}
pre{background:#0f172a;color:#e2e8f0;padding:10px;border-radius:10px;max-height:300px;overflow:auto;font-size:12px;white-space:pre-wrap}</style></head><body>
<header><a href="/" style="color:#fff">⌨ KeyPresser</a><span style="flex:1"></span><b>☁ Server PC</b><span style="flex:1"></span><a href=/logout>Logout</a></header>
<div class=bar></div><main>
<div class=card><b>What it is</b><p class=muted style="margin:6px 0 0">A PC that lives <b>inside this server</b>: real Google Chrome on a
virtual screen, running the same KeyPresser app as your Windows PCs. It shows up in <b>Your PCs</b> - open it to watch, use ⚡ Live, and run projects.
Your Windows PC can be off. One Chrome <b>profile per Gmail</b>: make the profile here, then log in yourself in <b>🖥 Live browser</b> (real live screen: type, click, scroll).</p></div>
<div class="card k" id=setup></div>
<div id=list></div>
<div class="card k"><h2>➕ New server PC</h2>
<div class=row2><input id=nm placeholder="Name, e.g. Cloud 1" style="flex:1 1 200px"><button onclick="add()">☁ Add + start</button><span id=addmsg class=muted></span></div>
<p class=muted style="margin:0">Each one uses about 1-3 GB of memory while Chrome is open.</p></div>
<div class="card k" id=logbox style="display:none"><h2>📄 Log <small class=muted id=logname></small></h2><pre id=logs></pre></div>
</main><script>
const $=i=>document.getElementById(i),esc=s=>String(s==null?'':s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
async function post(a,d){const r=await (await fetch('/ui/serverpc/'+a,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(d||{})})).json();
 return r}
async function act(a,name,extra){const r=await post(a,Object.assign({name},extra||{}));
 if(a=='logs'){$('logbox').style.display='';$('logname').textContent=name;$('logs').textContent=r.logs||r.msg||'';return}
 if(r.msg)alert(r.msg);load()}
async function add(){const n=$('nm').value.trim();if(!n)return;$('addmsg').textContent='⏳';
 const r=await post('add',{name:n,url:location.origin});$('addmsg').textContent=r.msg||'';if(r.ok)$('nm').value='';load()}
function login(name){const p=prompt('Profile name for this Gmail (e.g. gmail-deepak). Same name again = open that Gmail again.');
 if(p)act('login',name,{profile:p.trim()})}
function del(name){const c=prompt('Delete server PC “'+name+'” with ALL its Chrome profiles (Gmail logins)?\nType the delete code:');
 if(c)act('remove',name,{code:c})}
function mem(name,cur){const m=prompt('Memory for this server PC (1g - 6g). It restarts.',cur);if(m)act('restart',name,{mem:m.trim()})}
let D=null;
async function load(){D=await (await fetch('/ui/serverpc')).json();
 const fl=Object.values(D.files).every(x=>x),inf=D.info||{};
 $('setup').innerHTML=`<h2>⚙ Setup ${D.ready?'<small class=ok>✔ ready (helper '+esc(D.helper)+')</small>':'<small class=old>· one time</small>'}</h2>
 ${D.ready&&D.want&&D.want!=D.helper?`<p class=old>New helper in the update - run the setup line below again.</p>`:''}
 ${!D.here_ok?`<p class=bad>The server is not in /opt/keypresser - the helper expects that folder.</p>`:''}
 <div class=row2><b>Files:</b> ${fl?'<span class=ok>✔ here</span>':'<span class=old>missing</span>'} <button onclick="post('files').then(r=>{alert(r.msg);load()})">⬇ Get files</button>
 ${D.ready?`<button onclick="post('build').then(r=>{alert(r.msg);load()})">🔨 Rebuild browser box</button> <span class=muted>(new Chrome version - takes a few minutes)</span>`:''}</div>
 ${D.ready?`<div class=row2 class=muted>${(inf.disk_free||[''])[0]?`Disk: <b class=${+inf.disk_free<5000?'bad':''}>${(inf.disk_free/1024).toFixed(1)}</b> GB free · `:''}${(inf.mem_total||[''])[0]?`Memory: <b>${esc(inf.mem_free)}</b> MB free of ${esc(inf.mem_total)} MB · swap ${esc(inf.swap)} MB · `:''}box built: ${esc((inf.image||['?'])[0]).slice(0,19)}</div>`:
 `<p style="margin:6px 0">Log in to the server with SSH as root and run once:</p><p><code>${esc(D.setup)}</code></p>
 <p class=muted style="margin:0">It installs Docker, adds 4 GB swap and builds the browser box (5-10 min). ${D.why?'<br>Now: '+esc(D.why):''}</p>`}`;
 $('list').innerHTML=D.pcs.map(p=>{const run=/^running/.test(p.status);
  return `<div class="card k"><h2>☁ ${esc(p.name)} <small class=${run?'ok':'old'}>${esc(p.busy||(run?'● running':'○ '+(p.status||'stopped').split(' ')[0]))}</small>
   ${p.online?'<small class=ok>· app online</small>':''}</h2>
  <div class=row2 class=muted>${esc((p.status.split('\n')[1]||''))}</div>
  <div class=row2>${run?`<a href="/serverpc/view/${encodeURIComponent(p.name)}" target=_blank><button style="background:#22c55e;color:#fff">🖥 Live browser</button></a>`:''}
   <a class=btn href="/pc/${encodeURIComponent(p.name)}"><button>👁 Open (steps / run)</button></a>
   ${run?`<button onclick="act('stop','${esc(p.name)}')">⏹ Stop</button><button onclick="act('restart','${esc(p.name)}')">🔄 Restart</button>
   <button onclick="act('chrome-off','${esc(p.name)}')">✖ Close Chrome</button>`:`<button onclick="act('start','${esc(p.name)}')">▶ Start</button>`}
   <button onclick="mem('${esc(p.name)}','${esc(p.mem)}')">🧠 ${esc(p.mem)}</button>
   <select title="Screen size" onchange="if(this.value&&confirm('Change the screen to '+this.options[this.selectedIndex].text+'? It restarts.'))act('screen','${esc(p.name)}',{size:this.value});else this.value=''">
    <option value="">🖥 ${esc(p.screen)}</option><option value=phone>📱 Phone (Samsung A13 shape) 720×1600</option>
    <option value=pc>🖥 PC 1366×768</option><option value=hd>💻 Small 1280×720</option><option value=big>🖥 Big 1600×900</option></select>
   <button onclick="act('logs','${esc(p.name)}')">📄 Log</button><button onclick="del('${esc(p.name)}')">🗑</button></div>
  <div class=row2><b>Gmail profiles:</b> ${p.profiles.map(x=>`<span class=chip>${esc(x)}</span>`).join('')||'<span class=muted>none yet</span>'}
   ${run?`<button onclick="login('${esc(p.name)}')">➕ Add / open Gmail login</button>`:''}</div>
  <p class=muted style="margin:0">In a step: <b>Open link</b> → browser Chrome, profile = the name above.</p></div>`}).join('');
}
load();setInterval(()=>{if(!document.hidden)load()},8000);
</script></body></html>"""


SPC_VIEW_HTML = r"""<!doctype html><html><head><meta name=viewport
content="width=device-width,initial-scale=1"><title>🖥 {{name}} - live</title>
<style>html,body{margin:0;height:100%;background:#0f172a;font-family:system-ui,sans-serif}
.top{display:flex;gap:8px;align-items:center;padding:5px 10px;background:#312e81;color:#fff;font-size:14px}
.top a{color:#fff;text-decoration:none;background:#ffffff26;padding:4px 10px;border-radius:8px}
iframe{border:0;width:100%;height:calc(100% - 36px);display:block}</style></head><body>
<div class=top><b>🖥 {{name}}</b><span style="opacity:.8">live browser on the server · click inside, then type</span>
<span style="flex:1"></span><a href="/pc/{{name|urlencode}}">⌨ Steps / run</a><a href="/serverpc">☁ Server PC</a></div>
<iframe src="{{src}}" allow="clipboard-read; clipboard-write"></iframe></body></html>"""


CAM_HTML = r"""<!doctype html><html><head><meta name=viewport
content="width=device-width,initial-scale=1"><title>📷 {{name}} - live camera</title><meta name=robots content=noindex>
<style>*{box-sizing:border-box}html,body{margin:0;height:100%;background:#0b1120;color:#e2e8f0;font-family:system-ui,Segoe UI,Roboto,sans-serif}
#top{display:flex;gap:6px;align-items:center;flex-wrap:wrap;padding:6px 10px;background:#111827}
#top a{color:#c7d2fe;text-decoration:none}.pill{background:#1f2937;border-radius:99px;padding:4px 10px;font-size:13px}
.dot{display:inline-block;width:9px;height:9px;border-radius:50%;background:#64748b;margin-right:5px}.dot.on{background:#22c55e}.dot.wait{background:#f59e0b}
button,select{background:#334155;color:#fff;border:0;border-radius:9px;padding:8px 12px;font-size:14px;cursor:pointer}
button.on{background:#16a34a}button.red{background:#dc2626}#talk{background:#4f46e5;user-select:none;touch-action:none}#talk.on{background:#16a34a}
#wrap{position:absolute;top:50px;left:0;right:0;bottom:0;display:flex;align-items:center;justify-content:center}
video{max-width:100%;max-height:100%;background:#000;border-radius:6px}
#msg{position:absolute;inset:50px 0 0 0;display:flex;align-items:center;justify-content:center;text-align:center;color:#94a3b8;pointer-events:none;padding:20px;font-size:15px}
#stats{font-size:12px;color:#94a3b8}</style></head><body>
<div id=top><a href="/pc/{{name|urlencode}}">⬅</a><b>📷 {{name}}</b>
<span class=pill><span class=dot id=dot></span><span id=st>starting…</span></span>
<button id=startb onclick="go()">▶ Start</button><button id=stopb class=red onclick="stop()" style="display:none">⏹ Stop</button>
<button onclick="flip()" title="Front / back camera">🔄 <span id=camname>back</span></button>
<select id=q onchange="ctl({q:this.value})" title="Quality"><option value=low>Low (saves data)</option><option value=mid selected>Normal</option><option value=high>High</option></select>
<button id=snd onclick="sound()">🔇 Sound off</button>
<button id=talk title="Hold to talk through the phone">🎙 Hold to talk</button>
<button onclick="fs()">⛶</button><span id=stats></span></div>
<div id=wrap><video id=v autoplay playsinline muted></video></div><div id=msg>Press ▶ Start</div>
<script>
const NAME={{ name|tojson }},$=i=>document.getElementById(i);
let pc=null,sid=null,after=0,alive=false,cam='back',mic=null,tTx=null,timer=null,last={};
function st(t,c){$('st').textContent=t;$('dot').className='dot'+(c?' '+c:'')}
function msg(t){$('msg').style.display=t?'flex':'none';$('msg').innerHTML=t||''}
async function api(path,body){const r=await fetch(path,{method:body?'POST':'GET',headers:{'Content-Type':'application/json'},body:body?JSON.stringify(body):undefined});
 if(r.status==401){location.href='/login?next='+encodeURIComponent(location.pathname);throw 'login'}return r.json()}
function send(m){if(sid)return api('/ui/cam/'+sid+'/send',m).catch(()=>{})}
function ctl(o){Object.assign(last,o);send(Object.assign({type:'ctl'},o))}
async function go(){await stop(true);cam=$('camname').textContent;st('asking the phone…','wait');msg('📷 Asking the phone to start its camera…<br><small>It can take up to 15 s if the phone was idle.</small>');
 $('startb').style.display='none';$('stopb').style.display='';
 let r;try{r=await api('/ui/cam/'+encodeURIComponent(NAME)+'/start',{cam,q:$('q').value,mic:true})}catch(e){st('error');msg('✖ The server did not answer');return}
 sid=r.sid;after=0;alive=true;
 pc=new RTCPeerConnection({iceServers:r.ice});
 pc.addTransceiver('video',{direction:'recvonly'});
 tTx=pc.addTransceiver('audio',{direction:'sendrecv'});   // phone sound in, your voice out (when you hold 🎙)
 const ms=new MediaStream();$('v').srcObject=ms;
 pc.ontrack=e=>{ms.addTrack(e.track);if(e.track.kind=='video')msg('')};
 pc.onicecandidate=e=>{if(e.candidate)send({type:'cand',c:e.candidate.toJSON()})};
 pc.onconnectionstatechange=()=>{const s=pc&&pc.connectionState;
  if(s=='connected'){st('live','on');msg('')}
  else if(s=='connecting')st('connecting…','wait');
  else if(s=='disconnected')st('weak network…','wait');
  else if(s=='failed'){st('could not connect');msg('✖ The phone and this browser could not connect.<br><small>'+(r.relay?'Check the phone has internet.':'Run setup-turn.sh on the server (the relay) - needed on mobile data.')+'</small>')}};
 const off=await pc.createOffer();await pc.setLocalDescription(off);
 await send({type:'offer',sdp:pc.localDescription.sdp});
 timer=setTimeout(()=>{if(pc&&pc.connectionState!='connected'&&!pc.remoteDescription){st('no answer');
  msg('✖ The phone did not answer.<br><small>Is it online, with the newest KeyPresser app (with 📷 Live camera)? Try ☀ Wake first.</small>')}},30000);
 poll();stats()}
async function poll(){const my=sid;while(alive&&sid==my){let r;try{r=await api('/ui/cam/'+my+'/recv?after='+after+'&wait=15')}catch(e){await new Promise(x=>setTimeout(x,1500));continue}
 if(sid!=my)return;if(r.ended){st('ended');msg('Live camera ended. Press ▶ Start again.');return cleanup()}
 after=r.n;for(const m of r.msgs){try{
  if(m.type=='answer'){await pc.setRemoteDescription({type:'answer',sdp:m.sdp});st('connecting…','wait')}
  else if(m.type=='cand'&&m.c)await pc.addIceCandidate(m.c);
  else if(m.type=='state'){if(m.cam)$('camname').textContent=cam=m.cam;if(m.err){st('phone: '+m.err);msg('✖ '+m.err)}else if(m.msg)st(m.msg,'wait')}
  else if(m.type=='bye'){st('phone stopped');msg('The phone stopped the camera.');return cleanup()}}catch(e){console.log(e)}}}}
function cleanup(){alive=false;clearTimeout(timer);if(pc){try{pc.close()}catch(e){}}pc=null;
 if(mic){mic.getTracks().forEach(t=>t.stop());mic=null}$('startb').style.display='';$('stopb').style.display='none'}
async function stop(quiet){const s=sid;sid=null;cleanup();if(s){try{await api('/ui/cam/'+s+'/stop',{})}catch(e){}}if(!quiet){st('stopped');msg('Stopped. Nothing was recorded.')}}
function flip(){cam=cam=='back'?'front':'back';$('camname').textContent=cam;if(sid)ctl({cam})}
function sound(){const v=$('v');v.muted=!v.muted;$('snd').textContent=v.muted?'🔇 Sound off':'🔊 Sound on';$('snd').classList.toggle('on',!v.muted);if(!v.muted)v.play().catch(()=>{})}
async function talk(on){const b=$('talk');if(!pc||!tTx)return;
 if(on){try{if(!mic)mic=await navigator.mediaDevices.getUserMedia({audio:{echoCancellation:true,noiseSuppression:true}});
   const t=mic.getAudioTracks()[0];t.enabled=true;await tTx.sender.replaceTrack(t);b.classList.add('on');b.textContent='🎙 Talking…';ctl({talk:true})}
  catch(e){alert('Microphone not allowed in this browser')}}
 else{if(mic)mic.getAudioTracks().forEach(t=>t.enabled=false);b.classList.remove('on');b.textContent='🎙 Hold to talk';ctl({talk:false})}}
const tb=$('talk');tb.addEventListener('pointerdown',e=>{e.preventDefault();tb.setPointerCapture(e.pointerId);talk(true)});
['pointerup','pointercancel'].forEach(k=>tb.addEventListener(k,()=>talk(false)));
function fs(){const v=$('v');(v.requestFullscreen||v.webkitEnterFullscreen||function(){}).call(v)}
let prevB=0,prevT=0;
async function stats(){while(pc){try{const r=await pc.getStats();let w=0,h=0,f=0,b=0,relay=false;
  r.forEach(x=>{if(x.type=='inbound-rtp'&&x.kind=='video'){w=x.frameWidth||0;h=x.frameHeight||0;f=Math.round(x.framesPerSecond||0);b+=x.bytesReceived||0}
   if(x.type=='inbound-rtp'&&x.kind=='audio')b+=x.bytesReceived||0;
   if(x.type=='candidate-pair'&&x.state=='succeeded'&&x.nominated){const lc=r.get(x.localCandidateId),rc=r.get(x.remoteCandidateId);relay=(lc&&lc.candidateType=='relay')||(rc&&rc.candidateType=='relay')}});
  const now=Date.now(),kb=prevT?Math.round((b-prevB)*8/(now-prevT)):0;prevB=b;prevT=now;
  $('stats').textContent=w?`${w}×${h} · ${f} fps · ${kb} kbit/s · ${relay?'via relay':'direct'}`:''}catch(e){}
 await new Promise(x=>setTimeout(x,2000))}}
addEventListener('pagehide',()=>{if(sid)navigator.sendBeacon('/ui/cam/'+sid+'/stop',new Blob(['{}'],{type:'application/json'}))});
document.addEventListener('visibilitychange',()=>{});
st('ready');go();
</script></body></html>"""


UPDATES_HTML = r"""<!doctype html><html><head><meta name=viewport
content="width=device-width,initial-scale=1"><title>KeyPresser updates</title>
<style>""" + BASE_CSS + r"""
.k{margin:14px 0}.k h2{margin:0 0 6px;font-size:18px}.row2{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin:8px 0}
table{border-collapse:collapse;width:100%;font-size:14px}td,th{padding:6px 8px;border-bottom:1px solid #e2e8f0;text-align:left}
.cur{font-weight:700;color:#166534}.old{color:#b45309}.ok{color:#166534}.bad{color:#b91c1c}
.prog{height:8px;background:#e2e8f0;border-radius:99px;overflow:hidden;width:220px}.prog i{display:block;height:100%;background:#6366f1}
input[type=password]{padding:8px 10px;border-radius:10px;border:1px solid #cbd5e1;min-width:280px}</style></head><body>
<header><a href="/" style="color:#fff">⌨ KeyPresser</a><span style="flex:1"></span><b>⬆ Updates</b><span style="flex:1"></span><a href=/logout>Logout</a></header>
<div class=bar></div><main>
<div class=card><b>How it works</b><p class=muted style="margin:6px 0 0">The server gets the newest PC app and phone app from GitHub and hands them
only to its own signed PCs and phones. Press <b>⬆ Update all</b> - or update one first to try it. Keep the old build to go back.</p></div>
<div class="card k" id=srvcard><h2>🖥 This server <small class=muted>macro-recorder · server.py + ☁ Server PC files</small></h2>
<div class=row2 id=srvrow><span class=muted>checking…</span></div>
<div class=row2><button onclick="srvLoad(true)">🔄 Check GitHub</button>
<button id=srvbtn onclick="srvUp()" style="background:linear-gradient(135deg,#22c55e,#16a34a);color:#fff">⬆ Update server from GitHub</button>
<span id=srvmsg class=muted></span></div>
<p class=muted style="margin:0">Gets the newest server from GitHub, checks it, keeps the old one (data/server.py.bak) and restarts in a few seconds.
PCs and phones reconnect by themselves. The ☁ Server PC files come too - press 🔄 Restart on a server PC after.</p></div>
<div id=kinds></div>
<div class="card k"><h2>🔑 GitHub token <small class=muted id=tokst></small></h2>
<p class=muted style="margin:0">Only needed when the GitHub repos are <b>private</b>. Make a fine-grained token on GitHub
(Settings → Developer settings → Fine-grained tokens) with <b>read-only “Contents”</b> for the 2 repos. It is kept on this server only and never shown again.</p>
<div class=row2><input type=password id=tok placeholder="github_pat_…" autocomplete=off><button onclick="tok()">💾 Save token</button>
<button onclick="tok(true)">🗑 Remove</button><span id=tokmsg class=muted></span></div></div>
</main><script>
const $=i=>document.getElementById(i),esc=s=>String(s==null?'':s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const mb=n=>n?(n/1048576).toFixed(n>10485760?0:1)+' MB':'';
async function post(a,d){const r=await (await fetch('/ui/updates/'+a,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(d||{})})).json();
 if(r.msg)alert(r.msg);load();return r}
async function tok(rm){const t=rm?'':$('tok').value.trim();if(!rm&&!t)return;$('tokmsg').textContent='⏳';
 const r=await (await fetch('/ui/updates/token',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({token:t})})).json();
 $('tok').value='';$('tokmsg').textContent=r.msg||'';load()}
let SV={};
async function srvLoad(check){try{SV=await (await fetch('/ui/server'+(check?'?check=1':''),{cache:'no-store'})).json()}catch(e){return}
 $('srvrow').innerHTML=`<b>Running:</b> <span class=${SV.update?'old':'cur'}>${SV.build?'build '+esc(SV.build):'older build'}</span>
  <span class=muted>· GitHub newest: ${SV.newest?'build '+esc(SV.newest):'?'}</span>
  ${SV.update?'<b class=old>· newer server on GitHub</b>':(SV.newest?'<span class=ok>· ✔ up to date</span>':'')}
  ${SV.err?`<span class=bad>✖ ${esc(SV.err)}</span>`:''}${SV.update&&SV.notes?`<div class=muted style="flex-basis:100%">${esc(SV.notes)}</div>`:''}`}
async function srvUp(){
 if(!confirm((SV.update?'Update the server to build '+SV.newest:'The server looks up to date. Get it from GitHub again anyway')+'?\n\nIt restarts in a few seconds.'))return;
 const b=$('srvbtn');b.disabled=true;b.textContent='⏳ Updating…';
 let d={};try{d=await (await fetch('/ui/server/update',{method:'POST'})).json()}catch(e){d={ok:false,msg:'no answer'}}
 if(!d.ok){$('srvmsg').textContent='✖ '+(d.msg||'failed');b.disabled=false;b.textContent='⬆ Update server from GitHub';return}
 b.textContent='♻ Restarting…';const was=SV.code;await new Promise(r=>setTimeout(r,2500));
 for(let i=0;i<40;i++){await new Promise(r=>setTimeout(r,1500));
  try{const r=await fetch('/ui/server?check=1',{cache:'no-store'});if(r.ok){const v=await r.json();if(v.code!==was||!SV.update){SV=v;break}}}catch(e){}}
 b.disabled=false;b.textContent='⬆ Update server from GitHub';await srvLoad(true);
 $('srvmsg').textContent=SV.update?'✖ still old - try again':'✔ server is build '+SV.build}
srvLoad();
let D=null;
async function load(){D=await (await fetch('/ui/updates')).json();
 $('tokst').textContent=D.token?(D.token_env?'· set on the server (KP_GITHUB_TOKEN)':'· ✔ saved'):'· not set (fine while the repos are public)';
 $('kinds').innerHTML=Object.entries(D.kinds).map(([k,x])=>{const cur=x.current,gh=x.github;
  const newer=gh&&(!cur||gh.build>cur);
  return `<div class="card k"><h2>${esc(x.name)} <small class=muted>${esc(x.repo)}</small></h2>
  <div class=row2><b>Hands out:</b> ${cur?`<span class=cur>build ${cur}</span>`:'<span class=old>nothing yet</span>'}
   ${gh?`<span class=muted>· GitHub newest: build ${gh.build}</span>`:''}${newer?' <b class=old>· newer one on GitHub</b>':''}
   <span style="flex:1"></span><label><input type=checkbox ${x.auto?'checked':''} onchange="post('auto',{kind:'${k}',on:this.checked})"> get + use the newest by itself (every 6 h)</label></div>
  <div class=row2><button onclick="post('fetch',{kind:'${k}'})" ${x.busy?'disabled':''}>⬇ Get newest from GitHub</button>
   ${x.busy?`<span class=prog><i style="width:${Math.round((x.prog||0)*100)}%"></i></span> <span class=muted>${Math.round((x.prog||0)*100)}%</span>`:''}
   <button onclick="if(confirm('Send the update to every online ${k=='pc'?'PC':'phone'} that is older?'))post('push',{kind:'${k}'})" ${cur?'':'disabled'}>⬆ Update all</button>
   ${x.err?`<span class=bad>✖ ${esc(x.err)}</span>`:''}</div>
  ${x.builds.length?`<table><tr><th>On the server</th><th>Size</th><th>Got</th><th></th></tr>${x.builds.map(b=>`<tr><td class="${b.build==cur?'cur':''}">build ${b.build}${b.build==cur?' ✔ in use':''}</td>
   <td>${mb(b.size)}</td><td class=muted>${b.got?new Date(b.got*1000).toLocaleString():''}</td>
   <td>${b.build!=cur?`<button onclick="post('use',{kind:'${k}',build:${b.build}})">${b.build<cur?'↩ Go back to this':'Use this'}</button>`:''}</td></tr>`).join('')}</table>`:''}
  <h4 style="margin:12px 0 4px">${k=='pc'?'PCs':'Phones'}</h4>${x.machines.length?`<table>${x.machines.map(m=>`<tr><td>${m.online?'🟢':'⚪'} ${esc(m.name)}</td>
   <td class="${cur&&m.build<cur?'old':'ok'}">${esc(m.version||'?')}${cur&&m.build&&m.build<cur?' · older':''}</td>
   <td>${m.online&&cur&&m.build<cur?`<button onclick="post('push',{kind:'${k}',only:'${esc(m.name)}'})">⬆ Update this one</button>`:''}</td></tr>`).join('')}</table>`:'<p class=muted>none yet</p>'}</div>`}).join('');
 if(Object.values(D.kinds).some(x=>x.busy))setTimeout(load,1500)}
load();setInterval(load,15000);
</script></body></html>"""

GUEST_HTML = r"""<!doctype html><html><head><meta name=viewport
content="width=device-width,initial-scale=1"><title>{{name}} - live</title>
<meta name=robots content=noindex>
<style>*{box-sizing:border-box}html,body{margin:0;height:100%;background:#0b1120;color:#e2e8f0;
font-family:Segoe UI,Roboto,Arial,sans-serif}#top{display:flex;align-items:center;gap:10px;padding:8px 12px;
background:#111827;flex-wrap:wrap}#top b{font-size:16px}.pill{background:#1f2937;border-radius:999px;padding:4px 10px;font-size:13px}
.dot{display:inline-block;width:9px;height:9px;border-radius:50%;background:#64748b;margin-right:5px}.dot.on{background:#22c55e}
#wrap{position:absolute;top:44px;left:0;right:0;bottom:0;display:flex;align-items:center;justify-content:center;padding:6px}
#screen{max-width:100%;max-height:100%;object-fit:contain;border-radius:6px;background:#000}
button{background:#334155;color:#fff;border:0;border-radius:8px;padding:6px 12px;font-size:14px;cursor:pointer}
#msg{position:absolute;inset:0;display:flex;align-items:center;justify-content:center;text-align:center;color:#94a3b8;pointer-events:none}
</style></head><body>
<div id=top><b>📺 {{name}}</b><span class=pill><span class=dot id=dot></span><span id=st>connecting…</span></span>
<span class=pill>👁 view only</span><span class=pill id=left></span><span style="flex:1"></span>
<span id=rate style="font-size:12px;color:#94a3b8"></span><button onclick="fs()">⛶</button></div>
<div id=wrap><img id=screen alt=""><div id=msg>Waiting for the screen…</div></div>
<script>
const T=location.pathname.replace(/\/$/,''); const img=document.getElementById('screen');
const SM={after:0,cv:null,ctx:null,busy:false,again:false,url:null,old:null};let ended=false,frames=[];
function gone(){ended=true;document.body.innerHTML='<div style="display:flex;height:100vh;align-items:center;justify-content:center;text-align:center"><div><div style="font-size:48px">⏱</div><h2>This link has ended</h2></div></div>'}
async function info(){if(ended)return;try{const r=await fetch(T+'/info',{cache:'no-store'});if(r.status==410)return gone();
 const d=await r.json();document.getElementById('dot').className='dot'+(d.online?' on':'');
 document.getElementById('st').textContent=d.online?'online':'offline';
 const m=Math.max(0,d.left);document.getElementById('left').textContent='⏱ ends in '+(m>=3600?Math.floor(m/3600)+' h '+Math.floor(m%3600/60)+' min':Math.floor(m/60)+':'+String(m%60).padStart(2,'0'))}catch(e){}}
async function step(){const r=await fetch(T+'/smart?after='+SM.after,{cache:'no-store'});
 if(r.status==410)return gone(); if(!r.ok){await new Promise(x=>setTimeout(x,1000));return}
 const buf=await r.arrayBuffer();if(buf.byteLength<4)return;
 const hl=new DataView(buf).getUint32(0);const hd=JSON.parse(new TextDecoder().decode(new Uint8Array(buf,4,hl)));
 let off=4+hl,drew=false;
 for(const f of hd.frames){const part=new Uint8Array(buf,off,f.len);off+=f.len;
  if(f.kind!='key'&&!SM.ctx){SM.after=f.sid;continue}
  let bm;try{bm=await createImageBitmap(new Blob([part],{type:'image/jpeg'}))}catch(e){continue}
  if(f.kind=='key'){const [W,H]=String(f.size).split('x').map(Number);if(!SM.cv)SM.cv=document.createElement('canvas');
   if(SM.cv.width!=(W||bm.width)||SM.cv.height!=(H||bm.height)){SM.cv.width=W||bm.width;SM.cv.height=H||bm.height}
   SM.ctx=SM.cv.getContext('2d');SM.ctx.drawImage(bm,0,0)}
  else{const Tl=f.tile,per=f.per||16;f.tiles.forEach(([c,rw],k)=>SM.ctx.drawImage(bm,(k%per)*Tl,Math.floor(k/per)*Tl,Tl,Tl,c*Tl,rw*Tl,Tl,Tl))}
  if(bm.close)bm.close();SM.after=f.sid;drew=true}
 if(drew){show();const n=Date.now();frames.push(n);frames=frames.filter(x=>n-x<3000);
  document.getElementById('rate').textContent=(frames.length/3).toFixed(1)+' updates/s';document.getElementById('msg').style.display='none'}}
function show(){if(SM.busy){SM.again=true;return}SM.busy=true;SM.cv.toBlob(b=>{SM.busy=false;
 if(b){if(SM.old)URL.revokeObjectURL(SM.old);SM.old=SM.url;SM.url=URL.createObjectURL(b);img.src=SM.url}
 if(SM.again){SM.again=false;show()}},'image/jpeg',0.93)}
async function loop(){while(!ended){if(document.hidden){await new Promise(x=>setTimeout(x,1000));continue}
 try{await step()}catch(e){await new Promise(x=>setTimeout(x,1500))}}}
function fs(){const w=document.getElementById('wrap');(w.requestFullscreen?w.requestFullscreen():null)}
img.addEventListener('contextmenu',e=>e.preventDefault());
info();setInterval(info,5000);loop();
</script></body></html>"""


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--host", default="0.0.0.0")
    p.add_argument("--port", type=int, default=5055)
    p.add_argument("--add-pc", default="")
    a = p.parse_args()
    if a.add_pc:
        tok = "kp_" + secrets.token_urlsafe(24)
        PCS[tok] = {"name": a.add_pc, "created": time.time()}
        save_pcs()
        print(tok)
        return
    try:
        from waitress import serve
        print(f"KeyPresser server on http://{a.host}:{a.port}  (waitress)")
        serve(app, host=a.host, port=a.port, threads=32)
    except ImportError:
        print(f"KeyPresser server on http://{a.host}:{a.port}  (flask dev)")
        app.run(host=a.host, port=a.port, threaded=True)


if __name__ == "__main__":
    main()
