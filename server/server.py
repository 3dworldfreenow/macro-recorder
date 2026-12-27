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
import json
import re
import os
import secrets
import threading
import time
from functools import wraps

from flask import (Flask, Response, abort, jsonify, redirect, render_template_string,
                   request, session, url_for)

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
LIVE_SECS = 300       # live mode switches off after 5 min without the page
ONLINE_SECS = 45      # no heartbeat for this long = offline
APP_CMDS = {"start", "stop", "pause", "resume", "restart_project",
            "open_project", "restart_app", "skip_step", "goto_step",
            "next_loop", "set_var", "shot", "get_terms", "update_app",
            "check_update", "get_file", "put_file"}
KEY_CMDS = {"key", "type", "click", "scroll"}          # need "allow remote keyboard"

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


load_pcs()


# ------------------------------------------------------------ PC side API
def pc_auth(fn):
    @wraps(fn)
    def inner(*a, **kw):
        tok = request.headers.get("Authorization", "")
        tok = tok[7:] if tok.startswith("Bearer ") else ""
        name = None
        for t, info in PCS.items():
            if tok and hmac.compare_digest(t, tok):
                name = info["name"]
        if not name:
            return jsonify(error="bad token"), 401
        return fn(name, *a, **kw)
    return inner


def _take_cmds(st):
    cmds, st["queue"] = st["queue"], []
    return cmds


def _reply(st):
    pics = st["live_until"] > time.time()
    live = pics or st.get("quick_until", 0) > time.time()
    return {"cmds": _take_cmds(st), "live": live, "pics": pics,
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
        st["cond"].notify_all()                 # wake waiting dashboards
    return jsonify(ok=True)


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
            "counts": s.get("counts", {}), "projects": s.get("projects", []),
            "keys_allowed": bool(s.get("keys_allowed")),
            "version": s.get("version", ""), "pc": s.get("pc", ""),
            "shot_time": st["shot_time"], "log": st["log"][-60:],
            "started": s.get("started", 0),
            "stream": s.get("stream", {}),
            "fps": round(len([t for t in st.get("frames", [])
                              if t > time.time() - 2]) / 2.0, 1),
            "ip": st["ip"]}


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


def _get_url(url, timeout=30):
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": "KeyPresser"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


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


@app.get("/pc/<name>")
@login_required
def pc_page(name):
    pc_by_name(name)
    return render_template_string(PC_HTML, name=name)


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
        del PCS[t]
        save_pcs()
        STATE.pop(name, None)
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
        shown = {k: v for k, v in args.items() if k != "text"}
        if cmd not in ("key", "type", "scroll"):     # no log flood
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
.muted{color:#64748b;font-size:13px}.grid{display:grid;gap:12px}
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
<button id=srvup style="display:none;background:linear-gradient(135deg,#22c55e,#16a34a);color:#fff" onclick="srvUpdate()">⬆ Update server</button>
<a href=/logout>Logout</a></header>
<div class=bar></div><main>
<div class=card><div class=row><b>Your PCs</b> <span class=muted id=info></span>
<span style="flex:1"></span><div class=row style="flex:1 1 260px;justify-content:flex-end">
<input id=newname placeholder="New PC name" style="flex:1 1 140px">
<button onclick=addpc()>➕ Add PC</button></div></div><div id=tok class=muted></div></div>
<div id=list class="grid pcs"></div></main>
<script>
async function load(){
 let r=await fetch('/ui/pcs'); if(r.status==401){location='/login';return}
 let pcs=await r.json(); let h='';
 for(const p of pcs){
  h+=`<div class="card pc" onclick="location='/pc/${encodeURIComponent(p.name)}'">
  <h3><span class="dot ${p.online?p.state:'offline'}"></span>${p.name}
  ${p.live?'<span style="color:#e11d48">⚡ LIVE</span>':''}</h3>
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
#fs #screen{max-width:100%;max-height:100%;width:auto;border-radius:0;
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
</style></head><body>
<header><a href=/>⬅</a><b>{{name}}</b><span id=badge></span><span style="flex:1"></span>
<a href="/pc/{{name|urlencode}}/files" style="background:#ffffff1f;padding:8px 11px;border-radius:10px">📝 Files</a>
<button id=livebtn onclick=toggleLive()>⚡ Live</button></header><div class=bar></div>
<main><div class="grid two">
<div>
 <div class=card><div id=head style="font-size:18px;font-weight:600"></div>
  <div id=step class=muted></div><div id=read class=muted></div>
  <div id=err style="color:#e11d48"></div></div>
 <div class=card><div class=shothead>
  <b>📺 Screen</b><span id=shotinfo class=muted></span><span style="flex:1"></span>
  <select id=every onchange="cmd('shot',{every:+this.value})">
   <option value=0.0334>🎬 30 per second (max)</option><option value=0.0667>15 per second</option>
   <option value=0.1>10 per second</option>
   <option value=0.25>⚡ 4 per second</option><option value=0.5>2 per second</option>
   <option value=1 selected>every 1 s</option><option value=2>every 2 s</option>
   <option value=5>every 5 s</option><option value=0>only when it changes</option></select>
  <button onclick="cmd('shot')">📸 Now</button>
  <button class=main onclick="fsOpen()">⛶ Full screen</button></div><br>
  <img id=screen alt="No picture yet - turn on ⚡ Live or tap 📸 Now">
  <div class=muted id=clickinfo></div></div>
 <div class=card><b>⌨ Remote keyboard</b> <span id=kbinfo class=muted></span>
  <div class=keys>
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
  <button onclick="if(confirm('Restart KeyPresser on this PC?'))cmd('restart_app')">♻ Restart app</button>
  <button style="background:#ffe4e6;color:#be123c" onclick="delPc(NAME)">🗑 Delete PC</button>
  <button id=updb onclick="if(confirm('Update KeyPresser on this PC to the newest version? It closes and opens again.'))cmd('update_app')">⬆ Update app</button>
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
<div id=fs><div id=fsbar>
 <b id=fsname></b><span id=fsinfo style="opacity:.8"></span><span style="flex:1"></span>
 <button id=fskb onclick="fsKb()">⌨ <span class=lbl>Keyboard: </span><i>OFF</i></button>
 <button id=fsmouse onclick="fsMouse()">🖱 <span class=lbl>Mouse: </span><i>OFF</i></button>
 <button onclick="fsKeysBar()">🔣<span class=lbl> Keys</span></button>
 <button onclick="fsPhoneKb()" title="Phone / tablet keyboard">📱<span class=lbl> Type</span></button>
 <select id=fsevery onchange="every_set(this.value)" style="padding:5px;border-radius:8px;min-width:74px;flex:0 0 auto">
  <option value=0.0334>30/s</option><option value=0.0667>15/s</option>
  <option value=0.1>10/s</option><option value=0.25>4/s</option><option value=1>1/s</option></select>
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
  let k=await api('/ack/'+d.id); if(k.id){a.textContent=(k.ok?'✔ ':'✖ ')+c+' '+(k.msg||'');return}}
 a.textContent='… '+c+' waiting for the PC (it checks every 15 s, faster in ⚡ Live)';
}
function key(k){if(k)cmd('key',{key:k})}
function typeText(){let t=document.getElementById('txt'); if(t.value){cmd('type',{text:t.value}); t.value=''}}
function gotoStep(){let n=prompt('Go to step number:'); if(n)cmd('goto_step',{n:+n})}
async function toggleLive(){live=!live; await api('/live',{method:'POST',
 headers:{'Content-Type':'application/json'},body:JSON.stringify({on:live})});
 if(live){cmd('shot',{every:+document.getElementById('every').value});screenLoop()} paint()}
function paint(){document.getElementById('livebtn').className=live?'live':'';
 document.getElementById('livebtn').textContent=live?'⚡ LIVE (tap to stop)':'⚡ Live'}
const img=document.getElementById('screen');
img.addEventListener('click',e=>{ if(fsOn||!S.keys_allowed)return;
 const r=img.getBoundingClientRect(); const fx=(e.clientX-r.left)/r.width, fy=(e.clientY-r.top)/r.height;
 if(confirm('Click on the PC here?'))cmd('click',{fx:fx,fy:fy})});
async function tick(){
 try{ S=await api('/state'+(live?'?live=1':''));}catch(e){return}
 const st=S.online?S.state:'offline';
 document.getElementById('badge').innerHTML=`<span class="dot ${st}"></span>${st}`;
 document.getElementById('head').textContent=(S.project||'-')+(S.sequence?'  ·  '+S.sequence:'')+(S.loop?'  ·  loop '+S.loop:'');
 document.getElementById('step').textContent=S.step||S.status||'';
 document.getElementById('read').textContent=S.read?'Last read: '+S.read:'';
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
 if(!live&&S.shot_time&&S.shot_time!=lastShot){lastShot=S.shot_time; img.src=B+'/shot.jpg?t='+lastShot;}
 const age=S.shot_time?Math.max(0,Date.now()/1000-S.shot_time):null;
 document.getElementById('shotinfo').textContent=age==null?'':(live?`${(streaming?S.fps:fps).toFixed(1)} pictures/s · `:'')+(age<1.5?'live':'picture '+Math.round(age)+' s old');
}
let fps=0, frames=[], looping=false, streaming=false;
function every(){return +document.getElementById('every').value}
function useStream(){ // 10+ pictures per second: one MJPEG stream
 if(live&&every()>0&&every()<=0.1){ if(!streaming){streaming=true; img.src=B+'/stream.mjpg?t='+Date.now();} return true}
 if(streaming){streaming=false; img.removeAttribute('src')} return false}
async function screenLoop(){ if(looping)return; looping=true;
 while(live){ if(useStream()){await new Promise(r=>setTimeout(r,500));continue}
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
function send(c,args){ // fire-and-forget, keeps order on the PC
 return fetch(B+'/cmd',{method:'POST',headers:{'Content-Type':'application/json'},
  body:JSON.stringify(Object.assign({cmd:c},args||{}))}).catch(()=>{})}
function fsMsg(t,ms){const m=document.getElementById('fsmsg');m.textContent=t;m.style.display='block';
 clearTimeout(m._t);m._t=setTimeout(()=>m.style.display='none',ms||1500)}
function every_set(v){document.getElementById('every').value=v;cmd('shot',{every:+v})}
async function fsOpen(){const fs=document.getElementById('fs');
 home=img.parentNode; document.getElementById('fswrap').prepend(img); fs.classList.add('on'); fsOn=true;
 document.getElementById('fsname').textContent=NAME+'  ';
 const e=document.getElementById('every'); if(+e.value>0.25){e.value='0.1'}
 document.getElementById('fsevery').value=e.value;
 if(!live)await toggleLive(); else cmd('shot',{every:+e.value});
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
 if(e.pointerType=='touch'&&pd.moved&&Math.abs(dy)>30){const p=pos(pd.e)||{};
  send('scroll',Object.assign({dy:dy>0?3:-3},p));pd.y=e.clientY}});
img.addEventListener('pointerup',e=>{clearTimeout(lpTimer); if(!pd)return; const d=pd; pd=null;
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
 document.getElementById('fsinfo').textContent=(S.online?'':'offline · ')+(live?(streaming?S.fps:fps).toFixed(1)+' pictures/s':'')+(age!=null&&age>3?' · picture '+Math.round(age)+' s old':'');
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
paint(); tick(); setInterval(tick,1000);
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
body.dark #tools{background:#1e293b;border-color:#334155}body.dark{background:#0f172a}
body.dark #msg{background:#1e293b;color:#cbd5e1}body.dark #plain{background:#212121;color:#eee}
@media(max-width:640px){ #tools button{padding:7px 9px;font-size:13px}#tools .lbl{display:none}
#tools .sep{display:none}#fsel{flex:1 1 100%;order:-1}}
</style></head><body>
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
  saved=f.text;setT(f.text);msg(`✔ 📚 <b>${esc(libName(cur))}</b> · ${(f.text.length/1024).toFixed(1)} KB · ${f.text.split('\n').length} lines · on the server`,'ok');return}
 msg('⏳ Asking '+esc(NAME)+' for '+esc(cur)+' …');
 const before=(await jget(B+'/file?path='+encodeURIComponent(cur))).time||0;
 const k=await pcCmd(NAME,'get_file',{path:cur});
 if(!k.ok){msg('✖ '+esc(k.msg||'failed'),'bad');return}
 let f={};for(let i=0;i<40;i++){f=await jget(B+'/file?path='+encodeURIComponent(cur));if((f.time||0)>before)break;await sleep(250)}
 if(typeof f.text!='string'){msg('✖ the file did not arrive','bad');return}
 saved=f.text;setT(f.text);
 msg(`✔ <b>${esc(cur)}</b> · ${(f.text.length/1024).toFixed(1)} KB · ${f.text.split('\n').length} lines · from the PC at ${new Date(f.time*1000).toLocaleTimeString()}`,'ok')}
async function save(){if(!cur){msg('Pick a file first, or ➕ New','bad');return}
 const v=check(false); if(!v)return; const text=getT();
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
 if(!extra.includes(f))extra.push(f); setCur(f); saved=''; setT(text);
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
 const v=check(false);if(!v)return;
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
setupEditor();
Promise.all([tick(),libList()]).then(()=>{const h=decodeURIComponent(location.hash.slice(1));
 if(h&&allFiles().includes(h)){setCur(h);load(true)}else if(!NAME&&!LIB.length)msg('📚 The library is empty - ⬆ Upload .json files (several at once is fine), or ➕ New. On a PC page use 📚 Copy to library.')});
setInterval(tick,3000);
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
