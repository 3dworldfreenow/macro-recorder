#!/usr/bin/env python3
"""
KeyPresser - touch-friendly Windows automation.

SEQUENCE tab: a list of steps run top to bottom, then repeated:
    - Mouse click at a point (once or many times)
    - Key press (once or many times)
    - Open a link
    - Wait
  Every step has its own random "then wait X-Y seconds" (0 is fine).

TIMER tabs (Key / Clicks / Links): things that repeat on their own random
timers at the same time.

Touch: everything works by tapping. While running, a small floating STOP
button is shown. Keyboard (optional): F7 add point at mouse, F8 start/stop,
ESC stop.

Needs: pip install pynput
"""

import sys as _sys
_sys.coinit_flags = 0          # comtypes: use a multithreaded COM apartment

import argparse
import ast
import base64
import ctypes
import math
import re
import json
import shutil
import os
import queue
import random
import subprocess
import sys
import threading
import time
import webbrowser
import tkinter as tk
import tkinter.font as tkfont
from tkinter import ttk, messagebox, filedialog

from pynput import keyboard, mouse
from pynput.keyboard import Key
from pynput.mouse import Button

if sys.platform == "win32":
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass

if getattr(sys, "frozen", False):
    BASE_DIR = os.path.dirname(sys.executable)
else:
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SETTINGS_FILE = os.path.join(BASE_DIR, "keypresser_settings.json")
PROJECTS_DIR = os.path.join(BASE_DIR, "projects")
# what belongs to a project (everything else is an app-wide setting)
PROJECT_KEYS = ("seqs", "cur", "steps", "loops", "key_on", "key", "kmin",
                "kmax", "limit", "pmin", "pmax", "restore", "points",
                "points_on", "links_on", "links", "pvars")


def safe_name(name):
    return re.sub(r'[\\/:*?"<>|]+', "_", (name or "").strip()) or "Project"


def project_path(name):
    return os.path.join(PROJECTS_DIR, safe_name(name) + ".json")


def list_projects():
    try:
        return sorted((f[:-5] for f in os.listdir(PROJECTS_DIR)
                       if f.lower().endswith(".json")), key=str.lower)
    except OSError:
        return []


def read_project(name):
    try:
        with open(project_path(name), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def write_project(name, data):
    os.makedirs(PROJECTS_DIR, exist_ok=True)
    d = {k: v for k, v in data.items() if k in PROJECT_KEYS}
    d["keypresser_project"] = 1
    path = project_path(name)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, indent=1, ensure_ascii=False)
    os.replace(tmp, path)


def new_project_data():
    return {"seqs": [{"name": "Sequence 1", "loops": "0", "steps": []}],
            "cur": 0}

# name -> keys pressed together
KEYS = {
    "Right Arrow (next)": (Key.right,),
    "Left Arrow (back)": (Key.left,),
    "Alt+Left (browser back)": (Key.alt, Key.left),
    "Esc": (Key.esc,),
    "Ctrl+Shift+W (close window)": (Key.ctrl, Key.shift, "w"),
    "Down Arrow": (Key.down,),
    "Up Arrow": (Key.up,),
    "Enter": (Key.enter,),
    "Space": (Key.space,),
    "Page Down": (Key.page_down,),
    "Page Up": (Key.page_up,),
    "Tab": (Key.tab,),
    "F5 (refresh)": (Key.f5,),
    "Ctrl+W (close tab)": (Key.ctrl, "w"),
    "Ctrl+Tab (next tab)": (Key.ctrl, Key.tab),
    "Alt+Tab (switch app)": (Key.alt, Key.tab),
    "Home": (Key.home,),
    "End": (Key.end,),
    "Backspace": (Key.backspace,),
    "Delete": (Key.delete,),
    "N": ("n",),
}


KEY_MODS = {"ctrl": Key.ctrl, "control": Key.ctrl, "shift": Key.shift,
            "alt": Key.alt, "win": Key.cmd, "windows": Key.cmd,
            "cmd": Key.cmd}
KEY_NAMES = {"enter": Key.enter, "return": Key.enter, "tab": Key.tab,
             "esc": Key.esc, "escape": Key.esc, "space": Key.space,
             "backspace": Key.backspace, "delete": Key.delete,
             "del": Key.delete, "insert": Key.insert, "ins": Key.insert,
             "up": Key.up, "down": Key.down, "left": Key.left,
             "right": Key.right, "home": Key.home, "end": Key.end,
             "pageup": Key.page_up, "pgup": Key.page_up,
             "pagedown": Key.page_down, "pgdn": Key.page_down,
             "capslock": Key.caps_lock, "menu": Key.menu,
             "printscreen": Key.print_screen, "plus": "+", "minus": "-"}
for _n in range(1, 13):
    KEY_NAMES[f"f{_n}"] = getattr(Key, f"f{_n}")


def parse_keys(name):
    """'Right Arrow (next)' (from the list) or any combo you type:
    j · shift+j · ctrl+enter · alt+left · F5 · # · ctrl+shift+t"""
    if name in KEYS:
        return KEYS[name]
    txt = (name or "").strip()
    if not txt:
        raise ValueError("type a key, like j or ctrl+enter")
    if len(txt) == 1:
        return (txt,)
    parts = [p.strip() for p in txt.split("+")]
    if parts[-1] == "" and len(parts) >= 2:        # "ctrl++"
        parts = parts[:-2] + ["+"]
    out = []
    for k, p in enumerate(parts):
        low = p.lower()
        last = k == len(parts) - 1
        if not last:
            if low not in KEY_MODS:
                raise ValueError(f"\u201c{p}\u201d is not ctrl / shift / "
                                 f"alt / win")
            out.append(KEY_MODS[low])
        elif low in KEY_NAMES:
            out.append(KEY_NAMES[low])
        elif low in KEY_MODS:
            out.append(KEY_MODS[low])
        elif len(p) == 1:
            out.append(p.lower() if any(m in (Key.ctrl, Key.alt, Key.cmd)
                                        for m in out) else p)
        else:
            raise ValueError(f"unknown key \u201c{p}\u201d (try: enter, "
                             f"tab, esc, up, f5, a, 1 …)")
    return tuple(out)
# single keys the recorder turns into Key steps
REC_KEYS = {Key.right: "Right Arrow (next)", Key.left: "Left Arrow (back)",
            Key.down: "Down Arrow", Key.up: "Up Arrow", Key.enter: "Enter",
            Key.page_down: "Page Down", Key.page_up: "Page Up",
            Key.tab: "Tab", Key.f5: "F5 (refresh)", Key.home: "Home",
            Key.end: "End", Key.delete: "Delete"}
CLICK_TYPES = ["Left", "Right", "Double"]

FONT = "Segoe UI"
SIZES = {"Small": 0.72, "Medium": 0.84, "Large": 1.0}
DIALOG_SIZES = {}          # remembered sizes of the step window etc.
DIALOG_TEST = {}           # test hooks: {"zoom": True, "scroll": 0.4}
SCALE = SIZES["Medium"]


def sz(n):
    """Scale a size for the chosen UI size (Small / Medium / Large)."""
    return max(1, int(round(n * SCALE)))
GREEN, GREEN_A = "#059669", "#10b981"
RED, RED_A = "#e11d48", "#f43f5e"
GREY = "#94a3b8"
BLUE = "#4f46e5"
INK = "#1e293b"
FIELD = dict(relief="flat", bd=0, highlightthickness=2,
             highlightbackground="#d5dcf2", highlightcolor="#6366f1",
             bg="white", fg=INK, insertbackground="#4f46e5")
HEADER_COLORS = ("#4f46e5", "#7c3aed", "#db2777", "#f97316")


def _hover(b):
    """Light up a button under the mouse / finger (modern feel)."""
    def enter(e):
        try:
            if str(b["state"]) != "disabled":
                b._hb = b.cget("bg")
                b.config(bg=b.cget("activebackground"))
        except tk.TclError:
            pass

    def leave(e):
        try:
            if getattr(b, "_hb", None) and \
                    b.cget("bg") == b.cget("activebackground"):
                b.config(bg=b._hb)
            b._hb = None
        except tk.TclError:
            pass
    b.bind("<Enter>", enter, add="+")
    b.bind("<Leave>", leave, add="+")
    return b


def gradient_strip(master, height=5, colors=HEADER_COLORS):
    """A thin colourful gradient bar."""
    c = tk.Canvas(master, height=height, highlightthickness=0, bd=0,
                  bg=colors[0])

    def mix(a, b, t):
        a = [int(a[i:i + 2], 16) for i in (1, 3, 5)]
        b = [int(b[i:i + 2], 16) for i in (1, 3, 5)]
        return "#%02x%02x%02x" % tuple(int(x + (y - x) * t)
                                       for x, y in zip(a, b))

    def draw(e=None):
        c.delete("all")
        w = max(1, c.winfo_width())
        seg = len(colors) - 1
        step = 4
        for x in range(0, w, step):
            f = x / max(1, w - 1) * seg
            k = min(int(f), seg - 1)
            c.create_rectangle(x, 0, x + step, height, width=0,
                               fill=mix(colors[k], colors[k + 1], f - k))
    c.bind("<Configure>", draw)
    return c


# ====================================================================
# helpers
# ====================================================================
def fnum(v, default=0.0):
    try:
        return float(str(v).strip())
    except Exception:
        return default


def fmt(v):
    if isinstance(v, str):
        return v
    v = round(float(v), 2)
    return str(int(v)) if v == int(v) else f"{v:g}"


def span(a, b):
    a, b = fnum(a), fnum(b)
    return fmt(a) if a == b else f"{fmt(a)}-{fmt(b)}"





# ------------------------------------------------------------ 🌐 new window
def webui_html():
    for base in (getattr(sys, "_MEIPASS", ""),
                 os.path.dirname(os.path.abspath(sys.argv[0])),
                 os.path.dirname(os.path.abspath(__file__))):
        f = os.path.join(base, "webui", "main.html")
        if base and os.path.isfile(f):
            with open(f, encoding="utf-8") as fh:
                return fh.read()
    return None



def _bad(msg):
    raise ValueError(msg)


def _formula_ok(f, what):
    try:
        check_formula(str(f))
    except (ValueError, SyntaxError) as e:
        _bad(f"{what}: {e}")


def _regex_ok(p, what="Regex"):
    try:
        re.compile(p)
    except re.error as e:
        _bad(f"{what} problem: {e}")


def validate_step(st, depth=0):
    """Check + clean a step that came from the new editor. Returns the
    clean step or raises ValueError with a friendly message."""
    if not isinstance(st, dict):
        _bad("bad step")
    st = json.loads(json.dumps(st))
    st.pop("_pid", None)
    k = st.get("type")
    if k not in STEP_TYPES:
        _bad("choose what the step should do")
    a_, b_ = sorted((max(0.0, fnum(st.get("amin", 0))),
                     max(0.0, fnum(st.get("amax", 0)))))
    st.update(amin=a_, amax=b_, name=str(st.get("name", "")).strip(),
              run="once" if st.get("run") == "once" else "every")
    if k in ("click", "key", "group"):
        t1, t2 = sorted((max(0.0, fnum(st.get("tmin", 0))),
                         max(0.0, fnum(st.get("tmax", 0)))))
        tv = str(st.get("times_expr") or st.get("times") or "1").strip()
        try:
            st["times"] = max(1, int(float(tv)))
            st.pop("times_expr", None)
        except ValueError:
            _formula_ok(tv, "How many times")
            st["times"], st["times_expr"] = 1, tv
        st.update(tmin=t1, tmax=t2)
    for f_ in ("x", "y", "cx", "cy", "nx", "ny", "dx", "dy"):
        if f_ in st:
            st[f_] = int(fnum(st[f_]))
    for f_ in ("aw", "ah"):
        if f_ in st:
            st[f_] = max(10, int(fnum(st[f_], 300)))
    if k == "key":
        parse_keys(str(st.get("key", "")))
    elif k == "link":
        st["url"] = fix_url(str(st.get("url", "")))
        if not st["url"]:
            _bad("please enter a link")
    elif k == "read":
        if st.get("mmode") == "regex":
            _regex_ok(st.get("pattern", ""))
        if st.get("save_as") and not VAR_RE.match(st["save_as"]):
            _bad("save the number as: one word, like n or unread")
    elif k == "find" and st.get("look") == "picture":
        if not str(st.get("img", "")).strip():
            _bad("✂ cut the picture to find first")
        if len(str(st["img"])) > 1_500_000:
            _bad("the picture is too big - cut a smaller part")
        st["conf"] = max(50.0, min(100.0, fnum(st.get("conf", 85), 85)))
        ch = max(0.0, min(100.0, fnum(st.get("chance", 100), 100)))
        if ch < 100:
            st["chance"] = ch
        else:
            st.pop("chance", None)
    elif k == "find":
        st.pop("look", None)
        if not str(st.get("keyword", "")).strip():
            _bad("type the word to find")
        if st.get("fmode") == "regex":
            _regex_ok(st["keyword"])
        ch = max(0.0, min(100.0, fnum(st.get("chance", 100), 100)))
        if ch < 100:
            st["chance"] = ch
        else:
            st.pop("chance", None)
    elif k == "count":
        if not VAR_RE.match(str(st.get("save_as", ""))):
            _bad("save it as: one word, like count")
        if st.get("by") == "count" and not str(st.get("keyword", "")).strip():
            _bad("type the word to count")
        if st.get("by") == "read":
            st["fmode"] = "regex"
        if st.get("use_n"):
            _formula_ok(st["use_n"], "N")
        if st.get("keyword") and st.get("fmode") == "regex":
            _regex_ok(st["keyword"])
    elif k == "paste":
        if st.get("source") == "ocr":
            st["pairs"] = [p_ for p_ in st.get("pairs", [])
                           if str(p_.get("find", "")).strip() or
                           str(p_.get("paste", "")).strip()]
            if not st["pairs"]:
                _bad("add at least one pair")
            if st.get("pmode") == "regex":
                for p_ in st["pairs"]:
                    _regex_ok(p_["find"], f"Regex \u201c{p_['find']}\u201d")
    elif k == "group":
        subs = st.get("steps") or []
        if not subs:
            _bad("add at least one sub-step")
        if depth > 4:
            _bad("groups inside groups: too deep")
        st["steps"] = [validate_step(x, depth + 1) for x in subs]
        if not st.get("foreach"):
            st.pop("foreach", None)
        if not st.get("accounts"):
            st.pop("accounts", None)
            st.pop("acc_close", None)
        ch = max(0.0, min(100.0, fnum(st.get("chance", 100), 100)))
        if ch < 100:
            st["chance"] = ch
        else:
            st.pop("chance", None)
    elif k == "set":
        if not VAR_RE.match(str(st.get("var", ""))):
            _bad("variable name: start with a letter (like user)")
        if st.get("op_set") == "formula":
            _formula_ok(st.get("value", ""), "Formula")
    elif k == "if":
        if st.get("op") == IF_CHANCE:
            v = fnum(st.get("value"), -1)
            if not 0 <= v <= 100:
                _bad("🎲 chance: write a number from 0 to 100")
            st["value"] = fmt(v)
            st.pop("var", None)
        elif not VAR_RE.match(str(st.get("var", ""))):
            _bad("write the variable to check (like user)")
    elif k == "ai":
        if not VAR_RE.match(str(st.get("save_as", ""))):
            _bad("save the reply as: one word, like reply")
        st["min_words"] = max(1, int(fnum(st.get("min_words"), 10)))
        if "ready_text" in st:                 # from the new window editor
            try:
                st["ready"], st["ready_default"] = ready_parse(
                    st.pop("ready_text"))
            except ValueError as e:
                _bad(str(e))
        rules = []
        for r_ in st.get("ready") or []:
            w = str((r_ or {}).get("words", "")).strip()
            reps_ = [str(x).strip() for x in (r_ or {}).get("replies") or []
                     if str(x).strip()]
            if not w and not reps_:
                continue
            if not w:
                _bad("ready replies: write the words to match for each "
                     "rule")
            if not reps_:
                _bad(f"ready replies: add a reply for “{w}”")
            rules.append({"words": w, "replies": reps_})
        dflt = [str(x).strip() for x in st.get("ready_default") or []
                if str(x).strip()]
        if rules:
            st["ready"] = rules
        else:
            st.pop("ready", None)
        if dflt:
            st["ready_default"] = dflt
        else:
            st.pop("ready_default", None)
        if rules or dflt:
            if st.get("ready_mode") not in READY_MODES:
                st["ready_mode"] = "fallback"
        else:
            st.pop("ready_mode", None)
    if k in ("read", "find", "count", "if", "ai"):
        for side in ("yes", "no"):
            st[f"{side}_step"] = max(1, int(fnum(st.get(f"{side}_step"), 1)))
            if st.get(f"on_{side}") not in ACTIONS:
                st[f"on_{side}"] = "Continue" if side == "yes" else "Stop"
            if st[f"on_{side}"] == "Open project" and \
                    not st.get(f"{side}_project"):
                _bad("choose the project to open")
            sp = st.get(f"{side}_set")
            if sp and sp.get("var"):
                if not VAR_RE.match(sp["var"]):
                    _bad("variable to change: one word, like user")
                if sp.get("op") == "formula":
                    _formula_ok(sp.get("value", ""), "Formula")
            else:
                st.pop(f"{side}_set", None)
    return st


def parse_script(what, raw):
    """'seq' or 'project' JSON text -> data (raises ValueError)."""
    try:
        d = json.loads(raw)
    except ValueError as e:
        raise ValueError(f"JSON problem: {e}")
    if what == "seq":
        if isinstance(d, list):
            d = {"steps": d}
        if not isinstance(d, dict) or "steps" not in d:
            raise ValueError('needs { "name": …, "steps": [ … ] }')
        check_steps(d["steps"])
    else:
        if isinstance(d, list):
            d = {"seqs": d}
        if not isinstance(d, dict) or not d.get("seqs"):
            raise ValueError('needs { "seqs": [ … ] }')
        for k, q in enumerate(d["seqs"], 1):
            if not isinstance(q, dict) or "steps" not in q:
                raise ValueError(f"sequence {k} needs \"steps\"")
            q.setdefault("name", f"Sequence {k}")
            q.setdefault("loops", "0")
            check_steps(q["steps"], f"sequence {k}, step")
    return d


def script_seq_lines(q, k):
    rep_ = q.get("loops", "0")
    rep_ = "forever" if str(rep_) in ("0", "") else f"{rep_} times"
    then = {"next": "→ next sequence",
            "goto": f"→ sequence {q.get('then_seq', '?')}",
            "project": f"→ open project {q.get('then_project', '?')}"
            }.get(q.get("then"), "stop")
    head = (f"📂 SEQUENCE {k}: {q.get('name', '')}   (repeat {rep_}, "
            f"when finished: {then})")
    return [head, "─" * min(len(head), 70)] + \
        readable_lines(q.get("steps", [])) + [""]


def web_windows():
    """hwnds of the new KeyPresser window(s) (Edge app windows)."""
    try:
        out = []
        u = ctypes.windll.user32
        buf = ctypes.create_unicode_buffer(300)
        for h, cls in _browser_windows().items():
            u.GetWindowTextW(h, buf, 300)
            if "KeyPresser" in buf.value:
                out.append(h)
        return out
    except Exception:
        return []


class WebUI:
    """The new (web-style) main window: a private server on this PC only
    plus an Edge app window. The engine stays the same."""

    def __init__(self, app):
        import http.server
        import secrets as _sec
        self.app = app
        self.token = _sec.token_urlsafe(24)
        self.html = webui_html()
        self.proc = None
        self.closed_at = None
        ui = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _ok_host(self):
                h = (self.headers.get("Host") or "").split(":")[0]
                return h in ("127.0.0.1", "localhost")

            def _send(self, code, body, ctype="application/json",
                      extra=None):
                b = body if isinstance(body, bytes) else body.encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(b)))
                self.send_header("Cache-Control", "no-store")
                for k, v in (extra or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(b)

            def _authed(self):
                import hmac as _h
                t = self.headers.get("X-KP", "")
                return self._ok_host() and t and _h.compare_digest(t,
                                                                   ui.token)

            def do_GET(self):
                if not self._ok_host():
                    return self._send(403, "{}")
                path, _, qs = self.path.partition("?")
                if path == "/":
                    import hmac as _h
                    q = dict(x.split("=", 1) for x in qs.split("&")
                             if "=" in x)
                    if not _h.compare_digest(q.get("t", ""), ui.token):
                        return self._send(403, "no", "text/plain")
                    return self._send(
                        200, ui.html or "missing webui/main.html",
                        "text/html; charset=utf-8",
                        {"Set-Cookie": f"kp={ui.token}; SameSite=Strict; "
                                       f"Path=/"})
                if path in ("/api/step", "/api/meta", "/api/job", "/api/vars",
                            "/api/projects", "/api/script", "/api/remote"):
                    if not self._authed():
                        return self._send(403, "{}")
                    q = dict(x.split("=", 1) for x in qs.split("&")
                             if "=" in x)
                    box = queue.Queue()
                    ui.app.root.after(0, lambda: box.put(
                        ui.app.web_get(path, q)))
                    try:
                        data = box.get(timeout=5)
                    except queue.Empty:
                        data = {}
                    return self._send(200, json.dumps(data))
                if path == "/api/state":
                    if not self._authed():
                        return self._send(403, "{}")
                    ui.app.web_last_poll = time.time()
                    ui.closed_at = None
                    return self._send(200, json.dumps(ui.app.wstate))
                self._send(404, "{}")

            def do_POST(self):
                path, _, qs = self.path.partition("?")
                if path == "/api/closed":
                    import hmac as _h
                    if self._ok_host() and _h.compare_digest(
                            qs.replace("t=", "", 1), ui.token):
                        ui.closed_at = time.time()
                    return self._send(200, "{}")
                if not self._authed():
                    return self._send(403, "{}")
                n = int(self.headers.get("Content-Length") or 0)
                try:
                    c = json.loads(self.rfile.read(n) or b"{}")
                except ValueError:
                    return self._send(400, "{}")
                box = queue.Queue()
                def run_it():
                    try:
                        res = ui.app.web_exec(c)
                    except Exception as e:
                        res = (False, f"error: {e}")
                    try:
                        ui.app.wstate = ui.app._wsnapshot()
                    except Exception:
                        pass
                    box.put(res)
                ui.app.root.after(0, run_it)
                try:
                    ok, msg = box.get(timeout=5)
                except queue.Empty:
                    ok, msg = True, ""
                out = {"ok": ok, "msg": msg}
                if isinstance(msg, dict):
                    out = {"ok": ok, "msg": msg.get("msg", ""), **msg}
                self._send(200, json.dumps(out))

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.port}/?t={self.token}"

    def open_window(self):
        """Edge (or Chrome) 'app' window - no address bar. True if opened."""
        exe = browser_exe("Edge") or browser_exe("Chrome")
        if not exe:
            return False
        prof = os.path.join(os.environ.get("LOCALAPPDATA") or
                            os.path.expanduser("~"), "KeyPresser", "window")
        try:
            os.makedirs(prof, exist_ok=True)
        except OSError:
            pass
        g = self.app.web_geom or "1180x820"
        m = re.match(r"(\d+)x(\d+)", g)
        w, h = (m.group(1), m.group(2)) if m else ("1180", "820")
        args = [exe, f"--app={self.url}", f"--window-size={w},{h}",
                f"--user-data-dir={prof}", "--no-first-run",
                "--no-default-browser-check", "--disable-features=Translate",
                "--disable-sync"]
        try:
            self.proc = subprocess.Popen(args, close_fds=True)
        except Exception:
            return False
        return True

    def window_alive(self):
        if self.proc is None:
            return False
        if self.proc.poll() is None:
            return True
        # Edge may hand the window to another process: trust the page
        return self.closed_at is None and \
            time.time() - self.app.web_last_poll < 4

    def close_window(self):
        try:
            if self.proc and self.proc.poll() is None:
                self.proc.terminate()
        except Exception:
            pass
# ------------------------------------------------------------ ☁ remote server
APP_BUILD = 0            # set by the build (GitHub run number)
APP_VERSION = f"2.0.{APP_BUILD}" if APP_BUILD else "2.0"
UPDATE_BASE = os.environ.get(
    "KP_UPDATE_URL",
    "https://github.com/3dworldfreenow/macro-recorder/releases/download/"
    "keypresser")


def _download(url, path, timeout=60, progress=None):
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": "KeyPresser"})
    with urllib.request.urlopen(req, timeout=timeout) as r, \
            open(path, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        got = 0
        while True:
            b = r.read(256 * 1024)
            if not b:
                break
            f.write(b)
            got += len(b)
            if progress and total:
                progress(got / total)


def _from_server():
    return bool(REMOTE.get("on") and REMOTE.get("url") and
                REMOTE.get("token") and not os.environ.get("KP_UPDATE_URL"))


def update_info():
    """{'build': N, ...} of the newest KeyPresser: from your ⬆ server when
    connected (it hands out what you chose there), else from GitHub."""
    import urllib.request
    if _from_server():
        try:
            d = _rhttp("GET", "/api/update/info?kind=pc", timeout=20)
            if int(d.get("build", 0)) > 0:
                d["src"] = "server"
                return d
        except Exception:
            pass                               # an older server: GitHub
    req = urllib.request.Request(UPDATE_BASE + "/version.json",
                                 headers={"User-Agent": "KeyPresser"})
    with urllib.request.urlopen(req, timeout=20) as r:
        d = json.loads(r.read().decode("utf-8"))
    d["src"] = "github"
    return d


def _get_update_file(name, dest, progress=None):
    """Download KeyPresser.zip / .exe - from the server (signed, checked
    with its sha256) or, if that is not possible, from GitHub."""
    import hashlib
    import urllib.request
    if _from_server():
        try:
            info = _rhttp("GET", "/api/update/info?kind=pc", timeout=20)
            f_ = (info.get("files") or {}).get(name)
            if f_:
                path = f"/api/update/file?kind=pc&name={name}"
                req = urllib.request.Request(
                    REMOTE["url"].rstrip("/") + path,
                    headers=remote_auth("GET", path, None))
                h = hashlib.sha256()
                with urllib.request.urlopen(req, timeout=300) as r, \
                        open(dest, "wb") as out:
                    total = int(r.headers.get("Content-Length") or 0)
                    got = 0
                    while True:
                        b = r.read(256 * 1024)
                        if not b:
                            break
                        out.write(b)
                        h.update(b)
                        got += len(b)
                        if progress and total:
                            progress(got / total)
                if h.hexdigest() != f_.get("sha256"):
                    raise RuntimeError("the download from the server is "
                                       "broken (checksum)")
                return "server"
        except RuntimeError as e:
            if "checksum" in str(e):
                raise
        except Exception:
            pass
    _download(UPDATE_BASE + "/" + name, dest, 300, progress)
    return "github"


def install_update(progress=None):
    """Download the new version and start a small helper that swaps the
    files when KeyPresser has closed, then starts it again.
    Projects and settings are kept. Returns the helper's path."""
    import tempfile
    import zipfile
    if not getattr(sys, "frozen", False):
        raise RuntimeError("updates work in the .exe only")
    exe = sys.executable
    folder = os.path.isdir(os.path.join(BASE_DIR, "_internal"))
    work = os.path.join(tempfile.gettempdir(), "KeyPresserUpdate")
    shutil.rmtree(work, ignore_errors=True)
    os.makedirs(work, exist_ok=True)
    args = " ".join(f'"{a}"' for a in sys.argv[1:]
                    if a not in ("--start", "--self-update"))
    bat = os.path.join(work, "update.bat")
    if folder:
        z = os.path.join(work, "KeyPresser.zip")
        _get_update_file("KeyPresser.zip", z, progress)
        with zipfile.ZipFile(z) as zf:
            zf.extractall(os.path.join(work, "new"))
        src = os.path.join(work, "new", "KeyPresser")
        if not os.path.isfile(os.path.join(src, "KeyPresser.exe")):
            raise RuntimeError("the download looks broken - try again")
        copy = (f'robocopy "{src}" "{BASE_DIR}" /E /R:5 /W:1 /NFL /NDL /NJH '
                f'/NJS /NP /XF keypresser_settings.json /XD projects >nul')
    else:
        new = os.path.join(work, "KeyPresser.exe")
        _get_update_file("KeyPresser.exe", new, progress)
        copy = (f'for /l %%i in (1,1,30) do (move /Y "{new}" "{exe}" >nul '
                f'2>&1 && goto moved || ping -n 2 127.0.0.1 >nul)\n:moved')
    pid = os.getpid()
    with open(bat, "w", encoding="oem", errors="replace") as f:
        f.write(f"""@echo off
:wait
tasklist /FI "PID eq {pid}" 2>nul | find "{pid}" >nul && (ping -n 2 127.0.0.1 >nul & goto wait)
{copy}
start "" "{exe}" {args}
""")
    # a clean environment, or a new single .exe thinks it is our helper
    env = {k: v for k, v in os.environ.items()
           if not k.upper().startswith(("_PYI", "_MEI"))}
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    env["KP_RESTARTED"] = "1"
    subprocess.Popen(["cmd", "/c", bat], creationflags=0x08000000,
                     close_fds=True, env=env)        # CREATE_NO_WINDOW
    return bat
REMOTE = {"url": "", "token": "", "on": False, "keys": False,
          "steppics": "off"}     # 📷 off / fail (when a step fails) / every


REMOTE_CLOCK = {"off": 0.0}         # server time - this PC's time


def remote_auth(method, path, body=b""):
    """🔐 Sign a request to the server with this PC's token (HMAC-SHA256
    over method, path, time, a random nonce and the body). The token is
    never sent, a copied request can't be sent again, and a changed
    picture or command is refused."""
    import hashlib
    import hmac as _hmac
    import secrets as _sec
    tok = REMOTE["token"].encode()
    t = str(int(time.time() + REMOTE_CLOCK["off"]))
    nonce = _sec.token_hex(12)
    msg = "\n".join([method.upper(), path, t, nonce,
                     hashlib.sha256(body or b"").hexdigest()])
    return {"X-KP-Id": hashlib.sha256(tok).hexdigest()[:16], "X-KP-Time": t,
            "X-KP-Nonce": nonce,
            "X-KP-Sig": _hmac.new(tok, msg.encode(), hashlib.sha256)
            .hexdigest()}


def _clock_fix(text):
    try:
        d = json.loads(text or "{}")
        if d.get("error") == "clock" and d.get("time"):
            REMOTE_CLOCK["off"] = float(d["time"]) - time.time()
            return True
    except Exception:
        pass
    return False


def _rhttp(method, path, body=None, raw=None, timeout=20, ctype=None,
           _again=True):
    import urllib.request
    import urllib.error
    url = REMOTE["url"].rstrip("/") + path
    data = raw if raw is not None else (json.dumps(body).encode()
                                        if body is not None else None)
    h = remote_auth(method, path, data)
    if data is not None:
        h["Content-Type"] = ctype or "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            out = json.loads(r.read().decode("utf-8") or "{}")
            if isinstance(out, dict) and out.get("time"):
                REMOTE_CLOCK["off"] += 0.3 * (float(out["time"]) -
                                              time.time() -
                                              REMOTE_CLOCK["off"])
            return out
    except urllib.error.HTTPError as e:
        if e.code == 401:
            txt = e.read().decode("utf-8", "replace")
            if _again and _clock_fix(txt):           # this PC's clock is off
                return _rhttp(method, path, body, raw, timeout, ctype, False)
            try:
                why = json.loads(txt).get("error", "")
            except Exception:
                why = ""
            raise RuntimeError("server says: " + (why or "wrong token"))
        raise RuntimeError(f"server error {e.code}")
    except urllib.error.URLError as e:
        raise RuntimeError(f"cannot reach server ({e.reason})")


def remote_file_path(rel):
    """Only these files can be seen / edited from the server:
    keypresser_settings.json and projects/<name>.json"""
    rel = str(rel or "").replace("\\", "/").strip()
    if rel == "keypresser_settings.json":
        return SETTINGS_FILE
    if rel.startswith("projects/") and rel.lower().endswith(".json"):
        name = rel[len("projects/"):-5]
        if name and "/" not in name and ".." not in name and \
                safe_name(name) == name:
            return os.path.join(PROJECTS_DIR, name + ".json")
    raise ValueError("that file can't be opened from the server")


STREAM_STATS = {"cap": 0.0, "enc": 0.0, "up": 0.0, "n": 0, "grabs": 0}


_FAST_T = {}


def _fast_method():
    """Try both ways to grab the screen a few times, then keep the faster
    one (PCs differ a lot: GPU drivers, VMs, remote desktop)."""
    a, b = _FAST_T.get("copy", []), _FAST_T.get("stretch", [])
    if len(a) < 4 or len(b) < 4:
        return "copy" if len(a) <= len(b) else "stretch"
    return "copy" if sorted(a)[len(a) // 2] < sorted(b)[len(b) // 2] \
        else "stretch"


def screen_jpeg(maxw=960, quality=45, fast=False):
    """Whole screen as a small JPEG (bytes, 'WxH')."""
    from PIL import Image
    vx, vy, vw, vh = virtual_screen()
    scale = min(1.0, maxw / float(vw))
    t0 = time.perf_counter()
    meth = _fast_method() if fast else ""
    if meth == "copy":
        # copy 1:1, shrink in memory
        raw, W, H = _grab_bgra(vx, vy, vw, vh, 1, True)
        t1 = time.perf_counter()
        img = Image.frombuffer("RGB", (W, H), raw, "raw", "BGRX", 0, 1)
        if scale < 1:
            img = img.resize((max(1, int(W * scale)), max(1, int(H * scale))),
                             Image.BILINEAR, reducing_gap=2.0)
    else:
        raw, W, H = _grab_bgra(vx, vy, vw, vh, scale, fast)
        t1 = time.perf_counter()
        img = Image.frombuffer("RGB", (W, H), raw, "raw", "BGRX", 0, 1)
    import io
    out = io.BytesIO()
    img.save(out, "JPEG", quality=quality, optimize=False)
    if fast:
        a = 0.2
        lst = _FAST_T.setdefault(meth, [])
        lst.append(time.perf_counter() - t0)
        del lst[:-20]
        STREAM_STATS["cap"] += a * ((t1 - t0) * 1000 - STREAM_STATS["cap"])
        STREAM_STATS["enc"] += a * ((time.perf_counter() - t1) * 1000 -
                                    STREAM_STATS["enc"])
    return out.getvalue(), f"{vw}x{vh}"


# ------------------------------------------------ 🚀 start with Windows
AUTORUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
INSTANCE_FILE = os.path.join(os.environ.get("LOCALAPPDATA") or BASE_DIR,
                             "KeyPresser", "instance.json")


def launch_cmd(extra=""):
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}" {extra}'.strip()
    py = sys.executable.replace("python.exe", "pythonw.exe")
    return f'"{py}" "{os.path.abspath(__file__)}" {extra}'.strip()


def autostart_on():
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, AUTORUN_KEY) as k:
            winreg.QueryValueEx(k, "KeyPresser")
        return True
    except OSError:
        return False


def autostart_set(on):
    """Start KeyPresser (hidden, connected to the server) when you sign in
    to Windows. No admin needed."""
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, AUTORUN_KEY, 0,
                        winreg.KEY_SET_VALUE) as k:
        if on:
            winreg.SetValueEx(k, "KeyPresser", 0, winreg.REG_SZ,
                              launch_cmd("--background"))
        else:
            try:
                winreg.DeleteValue(k, "KeyPresser")
            except FileNotFoundError:
                pass


def instance_ping(msg=b"ping"):
    """Is KeyPresser already running? (it listens on a local port)"""
    import socket
    try:
        with open(INSTANCE_FILE, encoding="utf-8") as f:
            d = json.load(f)
        with socket.create_connection(("127.0.0.1", int(d["port"])),
                                      timeout=1.5) as c:
            c.sendall(msg + b"\n")
            return c.recv(8).startswith(b"ok")
    except Exception:
        return False


def screen_image(maxw=1280):
    """Whole screen as a Pillow picture (for 🧩 smart live)."""
    from PIL import Image
    vx, vy, vw, vh = virtual_screen()
    scale = min(1.0, maxw / float(vw))
    if _fast_method() == "copy":
        raw, W, H = _grab_bgra(vx, vy, vw, vh, 1, True)
        img = Image.frombuffer("RGB", (W, H), raw, "raw", "BGRX", 0, 1)
        if scale < 1:
            img = img.resize((max(1, int(W * scale)), max(1, int(H * scale))),
                             Image.BILINEAR, reducing_gap=2.0)
    else:
        raw, W, H = _grab_bgra(vx, vy, vw, vh, scale, True)
        img = Image.frombuffer("RGB", (W, H), raw, "raw", "BGRX", 0, 1)
    return img, f"{vw}x{vh}"


SMART_TILE = 64


def changed_tiles(prev, cur, tile=SMART_TILE, level=10):
    """Which tile x tile squares changed (list of (col, row)). Done with
    Pillow only: difference -> threshold -> two 8x shrinks."""
    from PIL import Image, ImageChops
    W, H = cur.size
    cols, rows = (W + tile - 1) // tile, (H + tile - 1) // tile
    d = ImageChops.difference(prev, cur).convert("L").point(
        lambda v: 255 if v > level else 0)
    if d.size != (cols * tile, rows * tile):
        pad = Image.new("L", (cols * tile, rows * tile))
        pad.paste(d, (0, 0))
        d = pad
    g = d.reduce(8).point(lambda v: 255 if v else 0).reduce(tile // 8)
    data = g.tobytes()
    return [(i % cols, i // cols) for i, v in enumerate(data) if v], \
        cols * rows


def tile_atlas(img, tiles, tile=SMART_TILE, per=16):
    """Put the changed squares next to each other in one picture."""
    from PIL import Image
    n = len(tiles)
    per = max(1, min(per, n))
    atlas = Image.new("RGB", (per * tile, ((n + per - 1) // per) * tile))
    for k, (c, r) in enumerate(tiles):
        atlas.paste(img.crop((c * tile, r * tile, c * tile + tile,
                              r * tile + tile)),
                    ((k % per) * tile, (k // per) * tile))
    return atlas, per


class RemoteClient:
    """Talks to your KeyPresser server: status out, commands in."""

    def __init__(self, app):
        self.app = app
        self.live, self.pics = False, False
        self.connected = False
        self.err = ""
        self.last_ok = 0
        self.every = 15.0
        self.shot_every = 1.0
        self.shot_now = False
        self.last_hash = None
        self.wake = threading.Event()
        self.frame, self.frame_taken, self.frame_sent_t = None, 0, 0
        self.frame_lock = threading.Lock()
        self.smart, self.need_key = False, True
        self.inq = queue.Queue()
        for fn in (self._hb_loop, self._live_loop, self._shot_loop,
                   self._stream_cap, self._stream_cap, self._stream_up,
                   self._stream_up, self._stream_up, self._input_loop,
                   self._smart_loop):
            threading.Thread(target=fn, daemon=True).start()

    # -- loops
    def _hb_loop(self):
        while True:
            if not (REMOTE["on"] and REMOTE["url"] and REMOTE["token"]):
                self.connected, self.live = False, False
                self.wake.wait(2)
                self.wake.clear()
                continue
            if not self.app.rsnap:
                time.sleep(0.3)                  # app not ready yet
                continue
            try:
                r = _rhttp("POST", "/api/hb", dict(self.app.rsnap), timeout=15)
                self.connected, self.err, self.last_ok = True, "", time.time()
                self._apply(r)
            except Exception as e:
                self.connected, self.err, self.live = False, str(e), False
                self.wake.wait(5)
                self.wake.clear()
                continue
            self.wake.wait(self.every)
            self.wake.clear()

    def _live_loop(self):
        while True:
            if not (self.live and self.connected):
                time.sleep(0.3)
                continue
            try:
                self._apply(_rhttp("GET", "/api/wait?t=10", timeout=20))
            except Exception:
                time.sleep(1)

    def _shot_loop(self):
        last = 0
        while True:
            time.sleep(0.03)
            if not (REMOTE["on"] and self.connected):
                continue
            streaming = self.live and self.pics and (
                0 < self.shot_every <= 0.1 or
                (self.smart and self.shot_every > 0))
            due = self.shot_now or (self.live and self.pics and self.shot_every > 0 and
                                    not streaming and
                                    time.time() - last >= self.shot_every)
            change = self.live and self.pics and self.shot_every == 0 and \
                time.time() - last >= 0.5
            if not (due or change):
                continue
            last = time.time()
            forced, self.shot_now = self.shot_now, False
            try:
                fast = self.live and self.pics and 0 < self.shot_every <= 0.5
                img, size = screen_jpeg(800 if fast else 960,
                                        38 if fast else 45)
                import hashlib
                hsh = hashlib.md5(img).hexdigest()
                if change and not forced and hsh == self.last_hash:
                    continue
                self.last_hash = hsh
                import urllib.request
                req = urllib.request.Request(
                    REMOTE["url"].rstrip("/") + "/api/shot", data=img,
                    method="POST", headers=dict(
                        remote_auth("POST", "/api/shot", img),
                        **{"Content-Type": "image/jpeg", "X-Screen": size}))
                urllib.request.urlopen(req, timeout=20).read()
            except Exception as e:
                self.err = f"screenshot: {e}"

    # -- fast stream (10-30 pictures per second)
    def _stream_up(self):
        """One uploader: keeps its connection open and always sends the
        newest picture (old ones are skipped)."""
        import http.client
        import urllib.parse
        conn, sent = None, 0
        while True:
            fr = self.frame
            if not (self.live and self.pics and self.shot_every and self.shot_every <= 0.1
                    and not self.smart and fr and fr[0] > sent):
                if conn and not (self.live and self.pics and 0 < self.shot_every <= 0.1):
                    try:
                        conn.close()
                    except Exception:
                        pass
                    conn = None
                time.sleep(0.01)
                continue
            with self.frame_lock:
                fr = self.frame
                if not fr or fr[0] <= self.frame_taken:
                    continue
                self.frame_taken = fr[0]
            t_cap, img, size = fr
            sent = t_cap
            try:
                u = urllib.parse.urlsplit(REMOTE["url"])
                if conn is None:
                    C = http.client.HTTPSConnection if u.scheme == "https" \
                        else http.client.HTTPConnection
                    conn = C(u.netloc, timeout=15)
                t_up = time.time()
                conn.request("POST", (u.path.rstrip("/") or "") + "/api/shot",
                             body=img, headers={
                                 **remote_auth("POST", "/api/shot", img),
                                 "Content-Type": "image/jpeg",
                                 "X-Screen": size,
                                 "X-Captured": f"{t_cap:.4f}"})
                conn.getresponse().read()
                STREAM_STATS["up"] += 0.2 * ((time.time() - t_up) * 1000 -
                                             STREAM_STATS["up"])
                STREAM_STATS["n"] += 1
            except Exception as e:
                self.err = f"screen stream: {e}"
                try:
                    conn.close()
                except Exception:
                    pass
                conn = None
                time.sleep(0.3)

    def _stream_cap(self):
        """Captures pictures at the chosen speed for the uploaders
        (two of these run side by side, each at half the speed)."""
        last_h = None
        while True:
            iv = self.shot_every * 2
            if not (self.live and self.pics and REMOTE["on"] and self.connected and
                    0 < iv <= 0.2 and not self.smart):
                time.sleep(0.05)
                continue
            t0 = time.time()
            try:
                img, size = screen_jpeg(640, 35, fast=True)
                import hashlib
                STREAM_STATS["grabs"] += 1
                h = hashlib.md5(img).digest()
                if h != last_h or t0 - self.frame_sent_t > 1.0:
                    last_h = h
                    self.frame_sent_t = t0
                    with self.frame_lock:
                        if not self.frame or self.frame[0] < t0:
                            self.frame = (t0, img, size)
            except Exception as e:
                self.err = f"screenshot: {e}"
                time.sleep(0.5)
            time.sleep(max(0.0, iv - (time.time() - t0)))

    # -- 🧩 smart live: only the squares that changed
    def _smart_loop(self):
        import http.client
        import io
        import urllib.parse
        prev, conn, last_key = None, None, 0.0
        while True:
            on = (self.live and self.pics and self.smart and REMOTE["on"]
                  and self.connected and self.shot_every > 0)
            if not on:
                prev = None
                if conn:
                    try:
                        conn.close()
                    except Exception:
                        pass
                    conn = None
                time.sleep(0.05)
                continue
            t0 = time.time()
            try:
                img, size = screen_image(1280)
                STREAM_STATS["grabs"] += 1
                kind, tiles, per = "delta", [], 16
                if prev is None or prev.size != img.size or self.need_key \
                        or t0 - last_key > 10:
                    kind = "key"
                else:
                    tiles, total = changed_tiles(prev, img)
                    if not tiles:
                        time.sleep(max(0.0, self.shot_every -
                                       (time.time() - t0)))
                        continue
                    if len(tiles) > total * 0.55:
                        kind = "key"
                out = io.BytesIO()
                if kind == "key":
                    img.save(out, "JPEG", quality=62, optimize=False)
                    tiles = []
                else:
                    atlas, per = tile_atlas(img, tiles)
                    atlas.save(out, "JPEG", quality=62, optimize=False)
                body = out.getvalue()
                u = urllib.parse.urlsplit(REMOTE["url"])
                if conn is None:
                    C = http.client.HTTPSConnection if u.scheme == "https" \
                        else http.client.HTTPConnection
                    conn = C(u.netloc, timeout=15)
                conn.request(
                    "POST", (u.path.rstrip("/") or "") + "/api/smart",
                    body=body, headers={
                        **remote_auth("POST", "/api/smart", body),
                        "Content-Type": "image/jpeg", "X-Kind": kind,
                        "X-Tiles": ";".join(f"{c},{r}" for c, r in tiles),
                        "X-Tile": str(SMART_TILE), "X-Per": str(per),
                        "X-Size": f"{img.size[0]}x{img.size[1]}",
                        "X-Screen": size})
                resp = conn.getresponse()
                r = json.loads(resp.read() or b"{}")
                if resp.status != 200:
                    raise RuntimeError(r.get("error") or resp.status)
                prev = img
                if kind == "key":
                    last_key, self.need_key = t0, False
                if r.get("need_key"):
                    self.need_key = True
                STREAM_STATS["n"] += 1
            except Exception as e:
                self.err = f"smart screen: {e}"
                prev = None
                try:
                    conn.close()
                except Exception:
                    pass
                conn = None
                time.sleep(0.5)
            time.sleep(max(0.0, self.shot_every - (time.time() - t0)))

    # -- commands
    def _apply(self, r):
        was = self.live
        self.live = bool(r.get("live"))
        self.pics = bool(r.get("pics", self.live))
        self.every = float(r.get("every", 15)) if self.live else \
            float(r.get("every", 15))
        if self.live and not was:
            self.shot_now = True
            self.wake.set()
        for c in r.get("cmds") or []:
            if c.get("cmd") in ("key", "type", "click", "scroll"):
                self.inq.put(c)              # keys stay in order, one by one
            else:
                threading.Thread(target=self._run, args=(c,),
                                 daemon=True).start()

    def _input_loop(self):
        while True:
            c = self.inq.get()
            self._run(c)

    def _fast_screen(self, a, c):
        """🚀 Fast live screen: the screen as live video (WebRTC) straight to
        the browser. Nothing is recorded."""
        old = getattr(self, "rtc", None)
        if c.get("cmd") == "cam_stop":
            if old and (not c.get("sid") or c.get("sid") == old.sid):
                old.stop()
                self.rtc = None
                a.log("🚀 fast live screen off")
            return self._ack(c, True, "fast screen stopped")
        if c.get("src") != "screen":
            return self._ack(c, False, "this PC has no camera - use 🚀 Fast "
                                       "on the screen")
        try:
            import kp_rtc
        except Exception as e:
            return self._ack(c, False, f"fast video is not in this build "
                                       f"({e})")
        ok, why = kp_rtc.available()
        if not ok:
            return self._ack(c, False, why)
        if old:
            old.stop()

        def grab(maxw):
            vx, vy, vw, vh = virtual_screen()
            sc = min(1.0, float(maxw) / max(1, vw))
            return _grab_bgra(vx, vy, vw, vh, sc, fast=True)
        sess = kp_rtc.Session(
            str(c.get("sid", "")), c.get("ice") or [],
            lambda m, p, b: _rhttp(m, p, b, timeout=25), grab,
            q=str(c.get("q", "mid")), log=a.log)
        self.rtc = sess
        sess.start()
        a.log(f"🚀 fast live screen on ({sess.q})")
        return self._ack(c, True, "🚀 fast screen starting")

    def _ack(self, c, ok, msg=""):
        try:
            _rhttp("POST", "/api/ack", {"id": c.get("id"), "cmd": c.get("cmd"),
                                        "ok": bool(ok), "msg": msg},
                   timeout=10)
        except Exception:
            pass

    def _run(self, c):
        n = c.get("cmd", "")
        a = self.app
        try:
            if n in ("key", "type", "click", "scroll"):
                if not REMOTE["keys"]:
                    return self._ack(c, False, "remote keyboard is OFF on "
                                     "this PC (☁ Connect → Allow)")
                a.sending = True
                try:
                    if n == "key":
                        keys = parse_keys(str(c.get("key", "")))
                        for k in keys:
                            a.kbc.press(k)
                            time.sleep(0.02)
                        for k in reversed(keys):
                            a.kbc.release(k)
                            time.sleep(0.01)
                        msg = str(c.get("key"))
                    elif n == "type":
                        a.kbc.type(str(c.get("text", "")))
                        msg = f"{len(str(c.get('text', '')))} letters"
                    elif n == "scroll":
                        dy = max(-30, min(30, int(c.get("dy", 0))))
                        if "fx" in c:
                            vx, vy, vw, vh = virtual_screen()
                            a.msc.position = (
                                int(vx + float(c.get("fx", 0)) * vw),
                                int(vy + float(c.get("fy", 0)) * vh))
                        a.msc.scroll(0, dy)
                        msg = f"scroll {dy}"
                    else:
                        vx, vy, vw, vh = virtual_screen()
                        x = int(vx + float(c.get("fx", 0)) * vw)
                        y = int(vy + float(c.get("fy", 0)) * vh)
                        a.msc.position = (x, y)
                        time.sleep(0.05)
                        b = str(c.get("button", "left")).lower()
                        if b == "move":
                            msg = f"mouse to {x},{y}"
                        else:
                            a.msc.click(Button.right if b == "right"
                                        else Button.left,
                                        2 if b == "double" else 1)
                            msg = f"{b} click at {x},{y}"
                finally:
                    a.sending = False
                if n != "key" and n != "type":
                    a.log(f"remote {n} {msg}")
                self.shot_now = self.live
                return self._ack(c, True, msg)
            if n in ("cam_start", "cam_stop"):
                return self._fast_screen(a, c)
            if n == "shot" and c.get("hd"):
                # 📸 one sharp full-size picture (not the small live one)
                import io as _io
                img, size = screen_image(100000)          # no shrinking
                out = _io.BytesIO()
                img.save(out, "JPEG", quality=92, subsampling=0,
                         optimize=False)
                data = out.getvalue()
                _rhttp("POST", f"/api/hd?size={size}", raw=data, timeout=60,
                       ctype="image/jpeg")
                return self._ack(c, True, f"HD picture {img.size[0]}×"
                                          f"{img.size[1]}, "
                                          f"{len(data) // 1024} KB")
            if n == "shot":
                if "every" in c:
                    self.smart = bool(c.get("smart"))
                    self.need_key = True
                    self.shot_every = max(0.0, float(c.get("every") or 0))
                    if 0 < self.shot_every < 1 / 30:
                        self.shot_every = 1 / 30        # max 30 per second
                self.shot_now = True
                return self._ack(c, True, "picture sent")
            box = queue.Queue()
            def on_main():
                try:
                    box.put(a.remote_exec(c))
                except Exception as e_:
                    box.put((False, str(e_)))
            a.root.after(0, on_main)
            ok, msg = box.get(timeout=10)
            if n == "get_file" and ok and isinstance(msg, dict):
                _rhttp("POST", "/api/file", msg, timeout=60)
                msg = f"sent {len(msg['text']) // 1024 + 1} KB"
            a.log(f"remote {n} {'ok' if ok else 'fail'} {msg}")
            self._ack(c, ok, msg)
            self.wake.set()                      # send fresh status now
        except ValueError as e:
            self._ack(c, False, str(e))
        except Exception as e:
            self._ack(c, False, f"error: {e}")

# ------------------------------------------------------------ AI (Gemini)
GEMINI = {"key": "", "base": "https://generativelanguage.googleapis.com"}
AI_DEFAULT_MODEL = "gemini-flash-latest"
AI_DEFAULT_PROMPT = ("Write a short, friendly reply to this email. Use at least "
                     "{min} words. Write only the reply text (no subject, no "
                     "notes).\n\nEmail:\n{text}")


def _dpapi(data, protect=True):
    """Windows: encrypt / decrypt bytes for this Windows user only."""
    from ctypes import wintypes

    class BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD),
                    ("pbData", ctypes.POINTER(ctypes.c_char))]
    buf = ctypes.create_string_buffer(data, len(data))
    src = BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    out = BLOB()
    fn = (ctypes.windll.crypt32.CryptProtectData if protect
          else ctypes.windll.crypt32.CryptUnprotectData)
    if not fn(ctypes.byref(src), None, None, None, None, 0,
              ctypes.byref(out)):
        raise OSError("DPAPI failed")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(out.pbData)


def key_save(key):
    import base64
    if not key:
        return ""
    try:
        return "dpapi:" + base64.b64encode(_dpapi(key.encode())).decode()
    except Exception:
        return "plain:" + key


def key_load(stored):
    import base64
    stored = stored or ""
    try:
        if stored.startswith("dpapi:"):
            return _dpapi(base64.b64decode(stored[6:]), False).decode()
    except Exception:
        return ""
    return stored[6:] if stored.startswith("plain:") else ""


def _gemini_http(path, body=None, key=None, timeout=60):
    import urllib.request
    import urllib.error
    key = key or GEMINI["key"]
    if not key:
        raise RuntimeError("no Gemini key - tap 🔑 Gemini key in the AI step")
    req = urllib.request.Request(
        GEMINI["base"].rstrip("/") + path,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json", "x-goog-api-key": key},
        method="POST" if body is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read().decode()).get("error", {}).get(
                "message", "")
        except Exception:
            msg = ""
        raise RuntimeError(f"Gemini error {e.code}: {msg or e.reason}")
    except urllib.error.URLError as e:
        raise RuntimeError(f"no connection to Gemini ({e.reason})")


def gemini_generate(prompt, model=AI_DEFAULT_MODEL, key=None):
    model = (model or AI_DEFAULT_MODEL).strip()
    if model.startswith("models/"):
        model = model[7:]
    d = _gemini_http(f"/v1beta/models/{model}:generateContent",
                     {"contents": [{"role": "user",
                                    "parts": [{"text": prompt}]}]}, key)
    cands = d.get("candidates") or []
    if not cands:
        why = (d.get("promptFeedback") or {}).get("blockReason", "")
        raise RuntimeError("Gemini gave no answer" + (f" ({why})" if why
                                                      else ""))
    parts = (cands[0].get("content") or {}).get("parts") or []
    text = "".join(p.get("text", "") for p in parts
                   if not p.get("thought")).strip()
    if not text:
        raise RuntimeError("Gemini gave an empty answer")
    return text


def gemini_models(key=None):
    d = _gemini_http("/v1beta/models?pageSize=200", None, key, timeout=20)
    out = []
    for m in d.get("models", []):
        if "generateContent" in (m.get("supportedGenerationMethods") or []):
            out.append(m.get("name", "").replace("models/", ""))
    return out


def ai_reply(text, prompt=AI_DEFAULT_PROMPT, min_words=10,
             model=AI_DEFAULT_MODEL, key=None):
    """Ask Gemini; make sure the answer has at least min_words words."""
    full = (prompt or AI_DEFAULT_PROMPT)
    full = full.replace("{min}", str(int(min_words)))
    full = full.replace("{text}", text) if "{text}" in full else \
        f"{full}\n\n{text}"
    out = gemini_generate(full, model, key)
    if len(out.split()) < min_words:
        out = gemini_generate(full + f"\n\n(Your last answer was too short. "
                              f"Use at least {int(min_words)} words.)",
                              model, key)
    return out


# ------------------------------------------------------------ Gmail search
GMAIL_FOLDERS = {"Spam": "in:spam", "Inbox": "in:inbox",
                 "All mail": "", "Everywhere": "in:anywhere",
                 "Sent": "in:sent", "Trash": "in:trash"}
GMAIL_CATS = {"Any tab": "", "Primary": "category:primary",
              "Promotions": "category:promotions",
              "Social": "category:social", "Updates": "category:updates",
              "Forums": "category:forums"}
GMAIL_FLAGS = {"Unread": "is:unread", "Read": "is:read",
               "Starred": "is:starred", "Important": "is:important",
               "Has attachment": "has:attachment"}


def _gmail_words(text):
    """One word / domain per line (commas also split)."""
    out = []
    for part in re.split(r"[\n,;]+", text or ""):
        w = part.strip()
        if w and w not in out:
            out.append(w)
    return out


def gmail_query(words, folder="Spam", any_word=True, sender=False,
                days=0, cat="Any tab", flags=()):
    ws = [f'"{w}"' if " " in w else w for w in words]
    parts = []
    if GMAIL_FOLDERS.get(folder):
        parts.append(GMAIL_FOLDERS[folder])
    if GMAIL_CATS.get(cat):
        parts.append(GMAIL_CATS[cat])
    for f in flags:
        if GMAIL_FLAGS.get(f):
            parts.append(GMAIL_FLAGS[f])
    if ws:
        if sender:
            parts.append("from:" + ("{" + " ".join(ws) + "}"
                                    if len(ws) > 1 else ws[0]))
        elif len(ws) > 1 and any_word:
            parts.append("{" + " ".join(ws) + "}")
        else:
            parts.extend(ws)
    if days:
        parts.append(f"newer_than:{int(days)}d")
    return " ".join(parts)


def gmail_url(query, account="0"):
    from urllib.parse import quote_plus
    account = (account or "0").strip()
    q = "#search/" + quote_plus(query, safe="") if query else "#inbox"
    # 📋 a saved list {domains} stays {domains}: filled in when the link opens
    q = re.sub(r"%7B([A-Za-z_]\w*)%7D", r"{\1}", q)
    if re.fullmatch(r"\{[A-Za-z_]\w*\}", account):      # a variable
        return f"https://mail.google.com/mail/u/{account}/{q}"
    if "@" in account:
        return ("https://mail.google.com/mail/u/?authuser="
                + quote_plus(account, safe="@") + q)
    return f"https://mail.google.com/mail/u/{int(account or 0)}/{q}"


def gmail_lists(url, variables):
    """📋 {name} in a Gmail search, where name is a saved list (a variable
    like 'gmail.com, yahoo.com' or one per line) -> the whole list as an
    "any of them" group {gmail.com yahoo.com}, read fresh at run time."""
    from urllib.parse import quote_plus
    if "mail.google.com" not in (url or "") or "#search/" not in url:
        return url
    head, tail = url.split("#search/", 1)
    tail = re.sub(r"%7B([A-Za-z_]\w*)%7D", r"{\1}", tail, flags=re.I)

    def one(m):
        name = m.group(1)
        if name not in variables:
            return m.group(0)
        items = [w.strip() for w in re.split(r"[\n,;|]+",
                                             str(variables[name]))
                 if w.strip()]
        if not items:
            return m.group(0)
        enc = "+".join(quote_plus(f'"{w}"' if " " in w else w, safe="@")
                       for w in items)
        before = tail[:m.start()]
        inside = before.count("%7B") > before.count("%7D")   # in {a b} already
        return enc if len(items) == 1 or inside else "%7B" + enc + "%7D"
    return head + "#search/" + re.sub(r"\{([A-Za-z_]\w*)\}", one, tail)


def set_gmail_account(url, acc):
    """Same Gmail page, other account (number like 1, or an email)."""
    acc = str(acc or "").strip()
    if acc.startswith("u/"):
        acc = acc[2:]
    if not acc or "mail.google.com" not in (url or ""):
        return url
    if "@" not in acc and not acc.isdigit():
        return url
    tail = url[url.index("#"):] if "#" in url else "#inbox"
    return gmail_url("", acc).split("#")[0] + tail


def account_text(a):
    """'Chrome · Work · Gmail u/1' for the accounts list."""
    parts = []
    if a.get("browser"):
        parts.append(a["browser"])
        parts.append(a.get("profile_name") or a.get("profile_dir")
                     or "last used profile")
    g = str(a.get("gmail", "")).strip()
    if g:
        parts.append("Gmail " + (g if "@" in g else f"u/{g}"))
    return " · ".join(parts) or "(same as the link)"


def parse_gmail_url(url):
    """Best effort: turn a Gmail search link back into the form fields."""
    from urllib.parse import unquote_plus
    r = {"account": "0", "folder": "All mail", "words": [], "any": True,
         "sender": False, "days": 0, "cat": "Any tab", "flags": []}
    if "mail.google.com" not in (url or ""):
        return None
    m = re.search(r"/mail/u/(\d+|\{[A-Za-z_]\w*\})", url)
    if m:
        r["account"] = m.group(1)
    m = re.search(r"authuser=([^&#]+)", url)
    if m:
        r["account"] = unquote_plus(m.group(1))
    m = re.search(r"#search/(.*)$", url)
    q = unquote_plus(m.group(1)) if m else ""
    for name, op in GMAIL_FOLDERS.items():
        if op and re.search(r"(^|\s)" + re.escape(op) + r"(\s|$)", q):
            r["folder"] = name
            q = re.sub(r"(^|\s)" + re.escape(op) + r"(?=\s|$)", " ", q)
    for name, op in GMAIL_CATS.items():
        if op and re.search(r"(^|\s)" + re.escape(op) + r"(\s|$)", q):
            r["cat"] = name
            q = re.sub(r"(^|\s)" + re.escape(op) + r"(?=\s|$)", " ", q)
    for name, op in GMAIL_FLAGS.items():
        if re.search(r"(^|\s)" + re.escape(op) + r"(\s|$)", q):
            r["flags"].append(name)
            q = re.sub(r"(^|\s)" + re.escape(op) + r"(?=\s|$)", " ", q)
    m = re.search(r"newer_than:(\d+)d", q)
    if m:
        r["days"] = int(m.group(1))
        q = q.replace(m.group(0), " ")
    if q.strip().startswith("from:"):
        r["sender"] = True
        q = q.strip()[5:]
    q = q.strip()
    if re.fullmatch(r"\{[A-Za-z_]\w*\}", q):     # 📋 a saved list
        pass
    elif q.startswith("{") and q.endswith("}"):
        q = q[1:-1]
    elif q.startswith("(") and q.endswith(")"):
        q = q[1:-1].replace(" OR ", " ")
    elif q:
        r["any"] = len(q.split()) <= 1
    r["words"] = [a or b for a, b in re.findall(r'"([^"]+)"|(\S+)', q)]
    return r

def fix_url(url):
    url = (url or "").strip()
    if url and "://" not in url and not url.lower().startswith(
            ("mailto:", "file:")):
        url = "https://" + url
    return url


BROWSERS = {
    "Chrome": {
        "exe": [r"%ProgramFiles%\Google\Chrome\Application\chrome.exe",
                r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe",
                r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"],
        "reg": "chrome.exe",
        "data": r"%LOCALAPPDATA%\Google\Chrome\User Data",
        "private": "--incognito"},
    "Edge": {
        "exe": [r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe",
                r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"],
        "reg": "msedge.exe",
        "data": r"%LOCALAPPDATA%\Microsoft\Edge\User Data",
        "private": "--inprivate"},
}


def browser_exe(name):
    """Full path of chrome.exe / msedge.exe, or None."""
    b = BROWSERS.get(name)
    if not b:
        return None
    for p in b["exe"]:
        path = os.path.expandvars(p)
        if os.path.isfile(path):
            return path
    try:
        import winreg
        for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                with winreg.OpenKey(root, "SOFTWARE\\Microsoft\\Windows\\"
                                          "CurrentVersion\\App Paths\\"
                                          + b["reg"]) as k:
                    path = winreg.QueryValue(k, None)
                    if path and os.path.isfile(path):
                        return path
            except OSError:
                pass
    except ImportError:
        pass
    return None


def browser_profiles(name):
    """[(folder, shown name), ...] e.g. [("Default", "Person 1"),
    ("Profile 2", "Work")], read from the browser's 'Local State' file."""
    b = BROWSERS.get(name)
    if not b:
        return []
    data = os.path.expandvars(b["data"])
    out = []
    try:
        with open(os.path.join(data, "Local State"), encoding="utf-8") as f:
            cache = json.load(f).get("profile", {}).get("info_cache", {})
        for folder, info in cache.items():
            nm = (info.get("name") or folder).strip()
            if info.get("gaia_name") and info.get("gaia_name") not in nm:
                nm = f"{nm} ({info['gaia_name']})"
            out.append((folder, nm))
    except Exception:
        pass
    if not out:
        try:
            for folder in os.listdir(data):
                if folder == "Default" or folder.startswith("Profile "):
                    if os.path.isdir(os.path.join(data, folder)):
                        out.append((folder, folder))
        except OSError:
            pass

    def key(p):
        if p[0] == "Default":
            return (0, 0)
        m = re.search(r"\d+", p[0])
        return (1, int(m.group()) if m else 999)
    return sorted(out, key=key)


def profile_dir_for(browser, value):
    """'Profile 2', or a profile's shown name like 'Work' -> its folder."""
    v = (value or "").strip()
    if not v or "{" in v:
        return ""
    try:
        profs = browser_profiles(browser)
    except Exception:
        profs = []
    for d, nm in profs:
        if v.lower() == d.lower():
            return d
    for d, nm in profs:
        if v.lower() == (nm or "").lower():
            return d
    return v


def link_args(url, opts):
    """Command line to open url in the chosen browser profile, or None."""
    name = (opts or {}).get("browser", "")
    name = next((b for b in BROWSERS if b.lower() == name.strip().lower()),
                name)
    exe = browser_exe(name)
    if not exe:
        return None
    args = [exe]
    pdir = profile_dir_for(name, opts.get("profile_dir"))
    if pdir:
        args.append(f"--profile-directory={pdir}")
    if opts.get("private") and name in BROWSERS:
        args.append(BROWSERS[name]["private"])
    if opts.get("new_window"):
        args.append("--new-window")
    if opts.get("maximize", True):
        args.append("--start-maximized")
    args.append(url)
    return args


BROWSER_CLASSES = ("Chrome_WidgetWin_1", "MozillaWindowClass",
                   "ApplicationFrameWindow", "OperaWindowClass")


def _browser_windows():
    """Visible top-level browser windows: {hwnd: class}."""
    u = ctypes.windll.user32
    out = {}
    me = os.getpid()
    buf = ctypes.create_unicode_buffer(256)
    PROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    def cb(h, _):
        if u.IsWindowVisible(h) and u.GetWindowTextLengthW(h) > 0:
            u.GetClassNameW(h, buf, 256)
            if buf.value in BROWSER_CLASSES:
                pid = ctypes.c_ulong()
                u.GetWindowThreadProcessId(h, ctypes.byref(pid))
                if pid.value != me:
                    out[h] = buf.value
        return True
    u.EnumWindows(PROC(cb), 0)
    return out


def _fg_browser():
    u = ctypes.windll.user32
    h = u.GetForegroundWindow()
    return h if h in _browser_windows() else None


def _maximize_new_browser(before, done, timeout=6.0):
    """Maximize the browser window that the link opened (a new window, or
    the browser window that came to the front)."""
    u = ctypes.windll.user32
    try:
        t0 = time.time()
        while time.time() - t0 < timeout:
            time.sleep(0.25)
            now = _browser_windows()
            new = [h for h in now if h not in before]
            target = new[-1] if new else None
            if target is None and time.time() - t0 > 1.5:
                target = _fg_browser()
            if target:
                time.sleep(0.3)
                u.ShowWindow(target, 3)             # SW_MAXIMIZE
                try:
                    u.SetForegroundWindow(target)
                except Exception:
                    pass
                break
    except Exception:
        pass
    finally:
        done.set()


def open_link(url, opts=None):
    """Open url: in a chosen Chrome / Edge profile, or the default browser.
    Returns an Event that is set when the window was maximized (or None)."""
    opts = opts or {}
    done = None
    if opts.get("maximize", True) and sys.platform == "win32":
        try:
            before = set(_browser_windows())
        except Exception:
            before = set()
        done = threading.Event()
        threading.Thread(target=_maximize_new_browser, args=(before, done),
                         daemon=True).start()
    args = link_args(url, opts) if opts.get("browser") else None
    if args:
        try:
            subprocess.Popen(args, close_fds=True)
            return done
        except Exception:
            pass
    try:
        if sys.platform == "win32":
            os.startfile(url)
        else:
            webbrowser.open(url, new=2)
    except Exception:
        webbrowser.open(url, new=2)
    return done


def link_where(opts):
    """Short text like 'Chrome · Work · incognito' (or '')."""
    b = (opts or {}).get("browser")
    if not b:
        return ""
    parts = [b, opts.get("profile_name") or "last used profile"]
    if opts.get("private"):
        parts.append("incognito" if b == "Chrome" else "InPrivate")
    if opts.get("new_window"):
        parts.append("new window")
    return " · ".join(parts)


def _guid(text):
    import uuid

    class GUID(ctypes.Structure):
        _fields_ = [("d1", ctypes.c_ulong), ("d2", ctypes.c_ushort),
                    ("d3", ctypes.c_ushort), ("d4", ctypes.c_ubyte * 8)]

    u = uuid.UUID(text)
    g = GUID()
    g.d1, g.d2, g.d3 = u.fields[0], u.fields[1], u.fields[2]
    for i, b in enumerate(u.bytes[8:]):
        g.d4[i] = b
    return g


def _tabtip_toggle():
    """Ask the Windows touch keyboard to show/hide (ITipInvocation.Toggle).
    Returns True if it worked."""
    try:
        ole32 = ctypes.windll.ole32
        ole32.CoInitialize(None)
        clsid = _guid("4ce576fa-83dc-4f88-951c-9d0782b4e376")
        iid = _guid("37c994e7-432b-4834-a2f7-dce1f13b834b")
        ptr = ctypes.c_void_p()
        hr = ole32.CoCreateInstance(ctypes.byref(clsid), None, 4,
                                    ctypes.byref(iid), ctypes.byref(ptr))
        if hr != 0 or not ptr.value:
            return False
        vt = ctypes.cast(ptr, ctypes.POINTER(
            ctypes.POINTER(ctypes.c_void_p)))[0]
        toggle = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p,
                                    ctypes.c_void_p)(vt[3])
        release = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vt[2])
        hr = toggle(ptr, ctypes.windll.user32.GetDesktopWindow())
        release(ptr)
        return hr == 0
    except Exception:
        return False


def open_touch_keyboard():
    """Show Windows' on-screen keyboard (touch keyboard, else osk)."""
    if sys.platform != "win32":
        return
    if _tabtip_toggle():
        return
    tabtip = (r"C:\Program Files\Common Files\microsoft shared\ink"
              r"\TabTip.exe")
    try:
        if os.path.exists(tabtip):
            os.startfile(tabtip)
            time.sleep(0.6)
            if _tabtip_toggle():
                return
    except Exception:
        pass
    try:
        subprocess.Popen(["osk.exe"], shell=True)
    except Exception:
        pass


def keyboard_button(master, bg="#db2777", abg="#ec4899", size=13):
    return tk.Button(master, text="⌨  Keyboard", command=open_touch_keyboard,
                     bg=bg, fg="white", activebackground=abg,
                     activeforeground="white", bd=0, relief="flat",
                     font=(FONT, sz(size), "bold"), padx=sz(16), pady=sz(8),
                     cursor="hand2", takefocus=0)


def screen_area(root):
    if sys.platform == "win32":
        try:
            gm = ctypes.windll.user32.GetSystemMetrics
            w, h = gm(78), gm(79)
            if w > 0 and h > 0:
                return gm(76), gm(77), w, h
        except Exception:
            pass
    return 0, 0, root.winfo_screenwidth(), root.winfo_screenheight()


def draw_box_on_screen(root, on_done, hide=()):
    """Dim the screen; drag a box with finger or mouse.
    on_done((left, top, right, bottom)) or on_done(None) if cancelled."""
    for w in hide:
        w.withdraw()
    x0, y0, w, h = screen_area(root)
    ov = tk.Toplevel(root)
    ov.overrideredirect(True)
    ov.geometry(f"{w}x{h}+{x0}+{y0}")
    ov.attributes("-topmost", True)
    try:
        ov.attributes("-alpha", 0.35)
    except Exception:
        pass
    c = tk.Canvas(ov, bg="black", highlightthickness=0, cursor="crosshair")
    c.pack(fill="both", expand=True)
    state = {"start": None, "rect": None, "lbl": None}

    ban = tk.Toplevel(root)
    ban.overrideredirect(True)
    ban.attributes("-topmost", True)
    ban.configure(bg="#1e3a5f")
    tk.Label(ban, text="Drag a box around where the word is", bg="#1e3a5f",
             fg="white", font=(FONT, 18, "bold")).pack(padx=24, pady=(14, 4))
    tk.Label(ban, text="press, drag, then let go", bg="#1e3a5f",
             fg="#cfe0f5", font=(FONT, 11)).pack()
    tk.Button(ban, text="CANCEL", bg=RED, fg="white", bd=0,
              activebackground=RED_A, activeforeground="white",
              font=(FONT, 14, "bold"), padx=30, pady=6,
              command=lambda: finish(None)).pack(pady=(10, 14))
    ban.update_idletasks()
    ban.geometry(f"+{(root.winfo_screenwidth() - ban.winfo_reqwidth()) // 2}"
                 f"+40")

    def finish(box):
        for win in (ban, ov):
            try:
                win.destroy()
            except Exception:
                pass
        for win in hide:
            try:
                win.deiconify()
            except Exception:
                pass
        on_done(box)

    def press(e):
        state["start"] = (e.x_root, e.y_root)
        if state["rect"]:
            c.delete(state["rect"])
            c.delete(state["lbl"])
        state["rect"] = c.create_rectangle(
            e.x_root - x0, e.y_root - y0, e.x_root - x0, e.y_root - y0,
            outline="#ffeb3b", width=3, fill="white", stipple="gray25")
        state["lbl"] = c.create_text(e.x_root - x0, e.y_root - y0 - 14,
                                     anchor="w", fill="#ffeb3b",
                                     font=(FONT, 12, "bold"), text="")

    def move(e):
        if not state["start"]:
            return
        sx, sy = state["start"]
        c.coords(state["rect"], sx - x0, sy - y0, e.x_root - x0,
                 e.y_root - y0)
        c.coords(state["lbl"], min(sx, e.x_root) - x0,
                 min(sy, e.y_root) - y0 - 14)
        c.itemconfig(state["lbl"], text=f"{abs(e.x_root - sx)} × "
                                        f"{abs(e.y_root - sy)}")

    def release(e):
        if not state["start"]:
            return
        sx, sy = state["start"]
        l, r = sorted((sx, e.x_root))
        t, b = sorted((sy, e.y_root))
        if r - l < 8 or b - t < 8:          # just a tap: try again
            state["start"] = None
            return
        finish((l, t, r, b))

    c.bind("<ButtonPress-1>", press)
    c.bind("<B1-Motion>", move)
    c.bind("<ButtonRelease-1>", release)
    ov.bind("<Escape>", lambda e: finish(None))

    def raise_banner():
        try:
            ov.focus_force()
            ban.attributes("-topmost", False)
            ban.attributes("-topmost", True)
            ban.lift(ov)
        except Exception:
            pass

    ov.after(50, raise_banner)
    ov.after(400, raise_banner)


def show_box_overlay(root, box, secs=2.5, color="#ffeb3b"):
    """Outline a box on screen for a moment (click-through)."""
    x0, y0, w, h = screen_area(root)
    key = "#ff00fe"
    ov = tk.Toplevel(root)
    ov.overrideredirect(True)
    ov.attributes("-topmost", True)
    try:
        ov.attributes("-transparentcolor", key)
    except Exception:
        pass
    ov.geometry(f"{w}x{h}+{x0}+{y0}")
    c = tk.Canvas(ov, bg=key, highlightthickness=0)
    c.pack(fill="both", expand=True)
    l, t, r, b = box
    c.create_rectangle(l - x0, t - y0, r - x0, b - y0, outline=color,
                       width=4)
    c.create_text(l - x0 + 4, t - y0 - 14, anchor="w", fill=color,
                  font=(FONT, 12, "bold"), text=f"{int(r - l)} × {int(b - t)}")
    ov.after(int(secs * 1000), ov.destroy)


def pick_on_screen(root, on_done, hide=()):
    """Dim the screen; the next tap gives its position (or None if
    cancelled)."""
    for w in hide:
        w.withdraw()
    x0, y0, w, h = screen_area(root)
    ov = tk.Toplevel(root)
    ov.overrideredirect(True)
    ov.geometry(f"{w}x{h}+{x0}+{y0}")
    ov.attributes("-topmost", True)
    try:
        ov.attributes("-alpha", 0.3)
    except Exception:
        pass
    c = tk.Canvas(ov, bg="black", highlightthickness=0, cursor="crosshair")
    c.pack(fill="both", expand=True)

    ban = tk.Toplevel(root)
    ban.overrideredirect(True)
    ban.attributes("-topmost", True)
    ban.configure(bg="#1e3a5f")
    tk.Label(ban, text="Tap the spot you want clicked", bg="#1e3a5f",
             fg="white", font=(FONT, sz(18), "bold")).pack(padx=24, pady=(14, 4))
    tk.Label(ban, text="(anywhere on the dimmed screen)", bg="#1e3a5f",
             fg="#cfe0f5", font=(FONT, sz(11))).pack()
    tk.Button(ban, text="CANCEL", bg=RED, fg="white", bd=0,
              activebackground=RED_A, activeforeground="white",
              font=(FONT, sz(14), "bold"), padx=30, pady=6,
              command=lambda: finish(None, None)).pack(pady=(10, 14))
    ban.update_idletasks()
    ban.geometry(f"+{(root.winfo_screenwidth() - ban.winfo_reqwidth()) // 2}"
                 f"+40")

    def finish(x, y):
        for win in (ban, ov):
            try:
                win.destroy()
            except Exception:
                pass
        for win in hide:
            try:
                win.deiconify()
            except Exception:
                pass
        on_done(x, y)

    c.bind("<ButtonPress-1>", lambda e: finish(e.x_root, e.y_root))
    ov.bind("<Escape>", lambda e: finish(None, None))

    def raise_banner():
        try:
            ov.focus_force()
            ban.attributes("-topmost", False)
            ban.attributes("-topmost", True)
            ban.lift(ov)
        except Exception:
            pass

    ov.after(50, raise_banner)
    ov.after(400, raise_banner)


# ====================================================================
# reading text on screen (Windows text first, then Windows OCR)
# ====================================================================
_GDI = {}


def _gdi():
    """Win32 screen-copy functions, set up once."""
    if _GDI:
        return _GDI
    from ctypes import wintypes as wt
    u, g = ctypes.windll.user32, ctypes.windll.gdi32
    u.GetDC.restype = wt.HDC
    u.GetDC.argtypes = [wt.HWND]
    u.ReleaseDC.argtypes = [wt.HWND, wt.HDC]
    g.CreateCompatibleDC.restype = wt.HDC
    g.CreateCompatibleDC.argtypes = [wt.HDC]
    g.CreateDIBSection.restype = wt.HBITMAP
    g.CreateDIBSection.argtypes = [wt.HDC, ctypes.c_void_p, wt.UINT,
                                   ctypes.POINTER(ctypes.c_void_p),
                                   wt.HANDLE, wt.DWORD]
    g.SelectObject.restype = wt.HGDIOBJ
    g.SelectObject.argtypes = [wt.HDC, wt.HGDIOBJ]
    g.StretchBlt.argtypes = [wt.HDC] + [ctypes.c_int] * 4 + [wt.HDC] + \
        [ctypes.c_int] * 4 + [wt.DWORD]
    g.BitBlt.argtypes = [wt.HDC] + [ctypes.c_int] * 4 + [wt.HDC] + \
        [ctypes.c_int] * 2 + [wt.DWORD]
    g.SetStretchBltMode.argtypes = [wt.HDC, ctypes.c_int]
    g.DeleteObject.argtypes = [wt.HGDIOBJ]
    g.DeleteDC.argtypes = [wt.HDC]

    class BMIH(ctypes.Structure):
        _fields_ = [("biSize", ctypes.c_uint32), ("biWidth", ctypes.c_int32),
                    ("biHeight", ctypes.c_int32), ("biPlanes", ctypes.c_uint16),
                    ("biBitCount", ctypes.c_uint16),
                    ("biCompression", ctypes.c_uint32),
                    ("biSizeImage", ctypes.c_uint32),
                    ("biXPelsPerMeter", ctypes.c_int32),
                    ("biYPelsPerMeter", ctypes.c_int32),
                    ("biClrUsed", ctypes.c_uint32),
                    ("biClrImportant", ctypes.c_uint32),
                    ("pad", ctypes.c_uint32 * 4)]
    _GDI.update(u=u, g=g, BMIH=BMIH)
    return _GDI


def _grab_bgra(x, y, w, h, scale=1, fast=False):
    """Screen pixels of a box as BGRA bytes (no extra libraries).
    Copies straight into a DIB section (no extra colour conversion)."""
    d = _gdi()
    u, g = d["u"], d["g"]
    W, H = max(1, int(w * scale)), max(1, int(h * scale))
    sdc = u.GetDC(None)
    mdc = g.CreateCompatibleDC(sdc)
    bi = d["BMIH"]()
    bi.biSize, bi.biWidth, bi.biHeight = 40, W, -H
    bi.biPlanes, bi.biBitCount, bi.biCompression = 1, 32, 0
    bits = ctypes.c_void_p()
    bmp = g.CreateDIBSection(mdc, ctypes.byref(bi), 0, ctypes.byref(bits),
                             None, 0)
    old = g.SelectObject(mdc, bmp)
    if W == int(w) and H == int(h):
        g.BitBlt(mdc, 0, 0, W, H, sdc, int(x), int(y), 0x00CC0020)
    else:
        g.SetStretchBltMode(mdc, 3 if fast else 4)  # 3 = fast, 4 = smooth
        g.StretchBlt(mdc, 0, 0, W, H, sdc, int(x), int(y), int(w), int(h),
                     0x00CC0020)                      # SRCCOPY
    g.GdiFlush()
    raw = ctypes.string_at(bits, W * H * 4)
    g.SelectObject(mdc, old)
    g.DeleteObject(bmp)
    g.DeleteDC(mdc)
    u.ReleaseDC(None, sdc)
    return raw, W, H


def _ocr_text(x, y, w, h):
    """Windows built-in OCR (Windows 10/11)."""
    import asyncio
    from winrt.windows.media.ocr import OcrEngine
    from winrt.windows.graphics.imaging import (SoftwareBitmap,
                                                BitmapPixelFormat,
                                                BitmapAlphaMode)
    from winrt.windows.storage.streams import DataWriter
    eng = OcrEngine.try_create_from_user_profile_languages()
    if eng is None:
        raise RuntimeError("Windows OCR is not available (add a language "
                           "in Windows settings)")
    big = max(w, h)
    scale = 2 if big * 2 <= 2500 else 1     # bigger text reads better
    data, W, H = _grab_bgra(x, y, w, h, scale)
    dw = DataWriter()
    dw.write_bytes(data)
    sb = SoftwareBitmap.create_copy_from_buffer(
        dw.detach_buffer(), BitmapPixelFormat.BGRA8, W, H,
        BitmapAlphaMode.IGNORE)

    async def run():
        return await eng.recognize_async(sb)

    return (asyncio.run(run()).text or "").strip()


def _uia_text(x, y):
    """Text Windows reports for the button / label / box at the point."""
    import comtypes
    import comtypes.client
    try:
        from comtypes.gen import UIAutomationClient as UIA
    except ImportError:
        comtypes.client.GetModule("UIAutomationCore.dll")
        from comtypes.gen import UIAutomationClient as UIA
    uia = comtypes.client.CreateObject(UIA.CUIAutomation,
                                       interface=UIA.IUIAutomation)
    el = uia.ElementFromPoint(UIA.tagPOINT(int(x), int(y)))
    parts = []
    try:
        if el.CurrentName:
            parts.append(el.CurrentName.strip())
    except Exception:
        pass
    try:
        vp = el.GetCurrentPattern(10002)                 # ValuePattern
        if vp:
            v = vp.QueryInterface(UIA.IUIAutomationValuePattern).CurrentValue
            if v and v.strip() and v.strip() not in parts:
                parts.append(v.strip())
    except Exception:
        pass
    return " ".join(p for p in parts if p)


def read_screen_text(method, x, y, w, h, want=None):
    """Read text at / around (x, y).
    method: 'auto' (Windows text, then OCR), 'uia' or 'ocr'.
    want: optional function(text)->bool; in auto mode OCR is also tried
    when the Windows text doesn't match.
    Returns (text, source, error)."""
    out = {"text": "", "src": "", "err": ""}

    def work():
        try:
            import comtypes
            comtypes.CoInitializeEx(0)
        except Exception:
            pass
        order = {"uia": ["uia"], "ocr": ["ocr"]}.get(method, ["uia", "ocr"])
        errs = []
        for m in order:
            try:
                if m == "uia":
                    t = _uia_text(x, y)
                else:
                    t = _ocr_text(int(x - w / 2), int(y - h / 2), int(w),
                                  int(h))
            except Exception as e:
                errs.append(f"{m}: {e}")
                continue
            if t:
                out["text"], out["src"] = t, m
                if want is None or want(t):
                    break
        if not out["text"] and errs:
            out["err"] = "; ".join(errs)

    th = threading.Thread(target=work, daemon=True)
    th.start()
    th.join(15)
    return out["text"], out["src"], out["err"]


NUM_RE = re.compile(r"-?\d[\d,]*(?:\.\d+)?")


# ---------------------------------------------------------------------
# finding a word / button on screen (for the Find & click step)
# ---------------------------------------------------------------------
def virtual_screen():
    try:
        gm = ctypes.windll.user32.GetSystemMetrics
        w, h = gm(78), gm(79)
        if w > 0 and h > 0:
            return gm(76), gm(77), w, h
    except Exception:
        pass
    return 0, 0, 1920, 1080


def run_com(fn, timeout=25):
    """Run fn() in its own COM-ready thread; returns its result."""
    out = {}

    def work():
        try:
            import comtypes
            comtypes.CoInitializeEx(0)
        except Exception:
            pass
        try:
            out["r"] = fn()
        except Exception as e:
            out["e"] = e

    th = threading.Thread(target=work, daemon=True)
    th.start()
    th.join(timeout)
    if "e" in out:
        raise out["e"]
    if "r" not in out:
        raise TimeoutError("took too long")
    return out["r"]


def _norm(t):
    return " ".join((t or "").split()).lower()


def kw_list(kw):
    """'Accept | OK | Yes' (or one per line) -> ['Accept', 'OK', 'Yes']."""
    parts = [p.strip() for p in re.split(r"[|\n]", kw or "")]
    return [p for p in parts if p] or ([kw] if kw else [])


def find_spans(mode, kw, text):
    """Where kw occurs in text, as (start, end) pairs.
    Several words separated by | : any of them."""
    text = text or ""
    if mode != "regex" and kw and ("|" in kw or "\n" in kw):
        out = []
        for one in kw_list(kw):
            out += find_spans(mode, one, text)
        return sorted(set(out))
    if mode == "regex":
        try:
            return [(m.start(), m.end()) for m in re.finditer(kw, text, re.I)
                    if m.end() > m.start()]
        except re.error:
            return []
    if mode == "equals":
        return [(0, len(text))] if _norm(text) == _norm(kw) and kw else []
    if not kw:
        return []
    return [(m.start(), m.end())
            for m in re.finditer(re.escape(kw), text, re.I)]


def _ocr_words(x0, y0, w, h):
    """OCR an area. Returns [(line_text, [(word, (l, t, r, b)), ...])] in
    screen coordinates."""
    import asyncio
    from winrt.windows.media.ocr import OcrEngine
    from winrt.windows.graphics.imaging import (SoftwareBitmap,
                                                BitmapPixelFormat,
                                                BitmapAlphaMode)
    from winrt.windows.storage.streams import DataWriter
    eng = OcrEngine.try_create_from_user_profile_languages()
    if eng is None:
        raise RuntimeError("Windows OCR is not available")
    big = max(w, h)
    scale = 2.0 if big * 2 <= 2500 else min(1.0, 2500.0 / big)
    data, W, H = _grab_bgra(x0, y0, w, h, scale)
    dw = DataWriter()
    dw.write_bytes(data)
    sb = SoftwareBitmap.create_copy_from_buffer(
        dw.detach_buffer(), BitmapPixelFormat.BGRA8, W, H,
        BitmapAlphaMode.IGNORE)

    async def run():
        return await eng.recognize_async(sb)

    res = asyncio.run(run())
    sx, sy = W / float(w), H / float(h)
    lines = []
    for ln in res.lines:
        words = []
        for wd in ln.words:
            r = wd.bounding_rect
            l, t = x0 + r.x / sx, y0 + r.y / sy
            words.append((wd.text, (l, t, l + r.width / sx,
                                    t + r.height / sy)))
        lines.append((" ".join(wt for wt, _ in words), words))
    return lines


def _ocr_matches(lines, mode, kw):
    out, seen = [], set()

    def add(text, rects, full=""):
        l = min(r[0] for r in rects)
        t = min(r[1] for r in rects)
        r_ = max(r[2] for r in rects)
        b = max(r[3] for r in rects)
        key = (round(l), round(t), round(r_), round(b))
        if key not in seen:
            seen.add(key)
            out.append({"text": text, "rect": (l, t, r_, b), "src": "ocr",
                        "full": full or text})

    for text, words in lines:
        offs, pos = [], 0
        for wt, rect in words:
            offs.append((pos, pos + len(wt), rect, wt))
            pos += len(wt) + 1
        if mode == "equals":
            for a, b, rect, wt in offs:
                if any(_norm(wt) == _norm(k) for k in kw_list(kw)):
                    add(wt, [rect], text)
        for s0, e0 in find_spans(mode, kw, text):
            rs = [rect for a, b, rect, wt in offs if a < e0 and b > s0]
            if rs:
                add(text[s0:e0], rs, text)
    return out


def _uia_find(x0, y0, w, h, whole, want):
    """Buttons / texts whose name matches, using Windows UI Automation."""
    import comtypes.client
    try:
        from comtypes.gen import UIAutomationClient as UIA
    except ImportError:
        comtypes.client.GetModule("UIAutomationCore.dll")
        from comtypes.gen import UIAutomationClient as UIA
    uia = comtypes.client.CreateObject(UIA.CUIAutomation,
                                       interface=UIA.IUIAutomation)
    if whole:
        top = uia.ElementFromHandle(ctypes.windll.user32.GetForegroundWindow())
    else:
        top = uia.ElementFromPoint(UIA.tagPOINT(int(x0 + w / 2),
                                                int(y0 + h / 2)))
        root = uia.GetRootElement()
        walker = uia.ControlViewWalker
        for _ in range(80):
            par = walker.GetParentElement(top)
            if not par or uia.CompareElements(par, root):
                break
            top = par
    cr = uia.CreateCacheRequest()
    cr.AddProperty(30005)                         # Name
    cr.AddProperty(30001)                         # BoundingRectangle
    cond = uia.CreatePropertyCondition(30022, False)   # not off-screen
    arr = top.FindAllBuildCache(4, cond, cr)      # 4 = all descendants
    out = []
    for i in range(arr.Length if arr else 0):
        e = arr.GetElement(i)
        try:
            name = e.CachedName
            if not name or not want(name):
                continue
            r = e.CachedBoundingRectangle
            l, t, r_, b = r.left, r.top, r.right, r.bottom
        except Exception:
            continue
        if r_ - l <= 0 or b - t <= 0:
            continue
        cx, cy = (l + r_) / 2, (t + b) / 2
        if x0 <= cx <= x0 + w and y0 <= cy <= y0 + h:
            out.append({"text": name.strip(), "rect": (l, t, r_, b),
                        "src": "uia"})
    return out


def find_area(st):
    if st.get("whole", True):
        return virtual_screen()
    aw, ah = fnum(st.get("aw", 300)), fnum(st.get("ah", 60))
    return (int(st.get("x", 0) - aw / 2), int(st.get("y", 0) - ah / 2),
            int(aw), int(ah))


def _inside(a, b):
    """Rect a lies inside rect b (and is smaller)."""
    return (a[0] >= b[0] - 1 and a[1] >= b[1] - 1 and a[2] <= b[2] + 1
            and a[3] <= b[3] + 1 and (a[2] - a[0]) * (a[3] - a[1])
            < (b[2] - b[0]) * (b[3] - b[1]))


def _uia_tighten(found, mode, kw, ocr=None):
    """'Contains' also matches big boxes (the whole mail, a paragraph) whose
    text has the phrase somewhere inside - clicking their middle misses.
    Keep the smallest boxes, and for a box with much more text than the
    phrase, find the phrase's own spot in it with OCR."""
    if mode == "equals" or not found:
        return found
    small = [m for m in found
             if not any(o is not m and _inside(o["rect"], m["rect"])
                        for o in found)]
    longest = max((len(k) for k in kw_list(kw)), default=0)
    out = []
    for m in small:
        if len(_norm(m["text"])) <= longest + 25:
            out.append(m)
            continue
        l, t, r, b = m["rect"]
        try:
            hits = ocr if ocr is not None else _ocr_matches(
                _ocr_words(int(l), int(t), int(r - l), int(b - t)), mode, kw)
        except Exception:
            hits = []
        if hits:
            out += hits
        # no spot found: drop this big box rather than click its middle
    return out


def not_filter(ms, nkw):
    """✖ But not: drop matches whose text (the whole button / line) has
    any of these words - like  -word  in Google."""
    bad = [_norm(k) for k in kw_list(nkw or "") if _norm(k)]
    if not bad:
        return ms
    return [m for m in ms
            if not any(b in _norm(m.get("full") or m.get("text", ""))
                       for b in bad)]


def _find_raw(method, mode, kw, area, whole, nkw=""):
    x0, y0, w, h = area
    order = {"uia": ["uia"], "ocr": ["ocr"]}.get(method, ["uia", "ocr"])
    errs = []
    for m in order:
        try:
            if m == "uia":
                found = _uia_tighten(
                    _uia_find(x0, y0, w, h, whole,
                              lambda nm: bool(find_spans(mode, kw, nm))),
                    mode, kw)
            else:
                found = _ocr_matches(_ocr_words(x0, y0, w, h), mode, kw)
        except Exception as e:
            errs.append(f"{m}: {e}")
            continue
        found = not_filter(found, nkw)
        if found:
            return found, m, ""
    return [], "", "; ".join(errs)


PICKED = {}     # Find "Random": spots already clicked this loop


def choose_target(matches, st, anchors=()):
    """Sort matches top-to-bottom, left-to-right and pick one."""
    ms = sorted(matches, key=lambda m: (round(m["rect"][1] / 12),
                                        m["rect"][0]))
    if not ms:
        return None, ms

    def ctr(m):
        l, t, r, b = m["rect"]
        return (l + r) / 2, (t + b) / 2

    which = st.get("which", "first")
    if which == "random":
        # a random one you did not click yet in this loop
        done = PICKED.setdefault(st.get("_pid", id(st)), [])
        fresh = [m for m in ms
                 if all(abs(ctr(m)[0] - x) > 12 or abs(ctr(m)[1] - y) > 12
                        for x, y in done)]
        if not fresh:
            done.clear()
            fresh = ms
        m = random.choice(fresh)
        done.append(ctr(m))
        return m, ms
    if which == "last":
        return ms[-1], ms
    if which == "number":
        k = int(fnum(st.get("n", 1), 1))
        return (ms[k - 1] if 1 <= k <= len(ms) else None), ms
    if which == "nearest":
        nx, ny = fnum(st.get("nx", 0)), fnum(st.get("ny", 0))
        return min(ms, key=lambda m: (ctr(m)[0] - nx) ** 2 +
                   (ctr(m)[1] - ny) ** 2), ms
    if which == "next to word":
        if not anchors:
            return None, ms

        def dist(m):
            cx, cy = ctr(m)
            return min(abs(cy - ctr(a)[1]) * 3 + abs(cx - ctr(a)[0])
                       for a in anchors)
        return min(ms, key=dist), ms
    return ms[0], ms


# ---------------------------------------------------------- 🖼 picture
def keep_awake(on):
    """☕ No sleep and no screen-off while KeyPresser waits or runs
    (Windows decides per thread: call it from the main thread)."""
    try:
        ES_CONTINUOUS, ES_SYSTEM, ES_DISPLAY = 0x80000000, 0x1, 0x2
        ctypes.windll.kernel32.SetThreadExecutionState(
            ES_CONTINUOUS | ((ES_SYSTEM | ES_DISPLAY) if on else 0))
    except Exception:
        pass


def parse_later(c):
    """⏰ {"minutes": 90} / {"hours": 1.5} / {"at": "14:30"} -> epoch."""
    now = time.time()
    if str(c.get("at", "")).strip():
        m = re.match(r"^\s*(\d{1,2})[:.](\d{2})\s*(am|pm)?\s*$",
                     str(c["at"]), re.I)
        if not m:
            raise ValueError("write the time like 14:30 or 2:30 pm")
        h, mi = int(m.group(1)), int(m.group(2))
        ap = (m.group(3) or "").lower()
        if ap == "pm" and h < 12:
            h += 12
        if ap == "am" and h == 12:
            h = 0
        if h > 23 or mi > 59:
            raise ValueError("that is not a time")
        lt = time.localtime(now)
        at = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, h, mi, 0, 0, 0,
                          -1))
        if at <= now + 5:
            at += 86400                           # that time tomorrow
        return at
    mins = fnum(c.get("minutes"), 0) + 60 * fnum(c.get("hours"), 0)
    if mins <= 0:
        raise ValueError("how many minutes?")
    if mins > 7 * 24 * 60:
        raise ValueError("at most 7 days")
    return now + mins * 60


def left_text(sec):
    sec = max(0, int(sec))
    h, r = divmod(sec, 3600)
    m, s_ = divmod(r, 60)
    return f"{h}:{m:02d}:{s_:02d}" if h else f"{m:02d}:{s_:02d}"


def _tpl_from_b64(b64):
    import numpy as np
    import cv2
    raw = base64.b64decode(str(b64).split(",")[-1])
    im = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
    if im is None:
        raise ValueError("the picture can't be read - cut it again")
    return im


def match_picture(screen, tpl, conf=85, scales=False, limit=60):
    """Where tpl (BGR) is in screen (BGR). Returns matches like Find's:
    [{"text": "93%", "rect": (l, t, r, b), "score": 0.93}] in screen
    pixels (offset 0,0). Every place is found once (no near repeats)."""
    import numpy as np
    import cv2
    need = max(0.5, min(1.0, fnum(conf, 85) / 100.0))
    sh, sw = screen.shape[:2]
    out = []
    for sc in ((1.0, 0.9, 1.1, 0.8, 1.25, 0.75, 1.5, 0.67) if scales
               else (1.0,)):
        t = tpl if sc == 1.0 else cv2.resize(
            tpl, None, fx=sc, fy=sc,
            interpolation=cv2.INTER_AREA if sc < 1 else cv2.INTER_LINEAR)
        th, tw = t.shape[:2]
        if th < 4 or tw < 4 or th > sh or tw > sw:
            continue
        if float(t.std()) < 2.0:          # one flat colour: compare plainly
            r = 1.0 - cv2.matchTemplate(screen, t, cv2.TM_SQDIFF_NORMED)
        else:
            r = cv2.matchTemplate(screen, t, cv2.TM_CCOEFF_NORMED)
        r = np.nan_to_num(r, nan=0.0, posinf=0.0, neginf=0.0)
        ys, xs = np.where(r >= need)
        if len(xs) > 4000:                # a busy screen: best ones first
            k = np.argsort(r[ys, xs])[::-1][:4000]
            ys, xs = ys[k], xs[k]
        for y, x in zip(ys.tolist(), xs.tolist()):
            out.append((float(r[y, x]), x, y, tw, th))
    out.sort(key=lambda m: -m[0])
    keep = []
    for sc_, x, y, tw, th in out:
        cx, cy = x + tw / 2, y + th / 2
        if any(abs(cx - (k[1] + k[3] / 2)) < max(tw, k[3]) / 2 and
               abs(cy - (k[2] + k[4] / 2)) < max(th, k[4]) / 2 for k in keep):
            continue
        keep.append((sc_, x, y, tw, th))
        if len(keep) >= limit:
            break
    return [{"text": f"{round(sc_ * 100)}%", "full": "",
             "rect": (x, y, x + tw, y + th), "score": round(sc_, 3),
             "src": "picture"} for sc_, x, y, tw, th in keep]


def picture_targets(st):
    """🖼 Find picture: (matches, source, error) for the step's area."""
    import numpy as np
    try:
        x0, y0, w, h = [int(v) for v in find_area(st)]
        raw, W, H = _grab_bgra(x0, y0, w, h)
        scr = np.frombuffer(raw, np.uint8).reshape(H, W, 4)[:, :, :3]
        ms = match_picture(np.ascontiguousarray(scr),
                           _tpl_from_b64(st.get("img", "")),
                           st.get("conf", 85), bool(st.get("scales")))
    except ImportError:
        return [], "", "picture search is not in this build"
    except Exception as e:
        return [], "", str(e)
    for m in ms:
        l, t, r, b = m["rect"]
        m["rect"] = (l + x0, t + y0, r + x0, b + y0)
    return ms, "picture", ""


def cut_picture(l, t, r, b, maxside=600):
    """✂ The screen inside a box as a small PNG (base64)."""
    w, h = int(r - l), int(b - t)
    if w < 4 or h < 4:
        raise ValueError("the box is too small")
    if w > maxside or h > maxside:
        raise ValueError(f"the box is too big ({w}×{h}) - cut just the "
                         f"icon or button (up to {maxside}×{maxside})")
    import io
    from PIL import Image
    raw, W, H = _grab_bgra(l, t, w, h)
    buf = io.BytesIO()
    Image.frombytes("RGBA", (W, H), raw, "raw", "BGRA").convert("RGB").save(
        buf, "PNG", optimize=True)
    png = buf.getvalue()
    return base64.b64encode(png).decode(), W, H


def find_targets(st):
    """Search the screen for the step's keyword.
    Returns (target or None, all matches in order, source, error)."""
    area = find_area(st)
    whole = st.get("whole", True)
    mode, kw = st.get("fmode", "contains"), st.get("keyword", "")
    method = st.get("method", "auto")
    if st.get("look") == "picture":
        ms, src, err = picture_targets(st)
        target, ordered = choose_target(ms, st)
        return target, ordered, src, err

    def work():
        ms, src, err = _find_raw(method, mode, kw, area, whole,
                                 st.get("not_kw", ""))
        anchors = []
        if ms and st.get("which") == "next to word" and st.get("near"):
            anchors, _, _ = _find_raw(method, "contains", st["near"], area,
                                      whole)
        return ms, src, err, anchors

    try:
        ms, src, err, anchors = run_com(work)
    except Exception as e:
        return None, [], "", str(e)
    target, ordered = choose_target(ms, st, anchors)
    return target, ordered, src, err


def count_on_screen(st):
    """For the Count step. Returns (value or None, matches, source, error)."""
    if st.get("by") == "read":
        x0, y0, w, h = find_area(st)
        text, src, err = read_screen_text(
            st.get("method", "auto"), x0 + w / 2, y0 + h / 2, w, h,
            want=lambda t: number_from({"mmode": "regex",
                                        "pattern": st.get("keyword", "")}
                                       if st.get("keyword") else {}, t)
            is not None)
        val = number_from({"mmode": "regex", "pattern": st["keyword"]}
                          if st.get("keyword") else {}, text)
        return val, [], src, err
    target, ms, src, err = find_targets(dict(st, which="first"))
    if not ms and err:
        return None, [], src, err
    return len(ms), ms, src, err


def find_rule_text(st):
    w = st.get("which", "first")
    if st.get("look") == "picture":
        wh = (f"{st.get('img_w', '?')}×{st.get('img_h', '?')}")
        w = {"number": f"#{int(fnum(st.get('n', 1), 1))}"}.get(w, w)
        return (f"🖼 picture {wh} ≥ {fmt(fnum(st.get('conf', 85), 85))}%"
                + (" (any size)" if st.get("scales") else "")
                + f" · {w}" + ("" if st.get("whole", True) else " · in area"))
    if w == "number":
        w = f"#{int(fnum(st.get('n', 1), 1))}"
    elif w == "next to word":
        w = f"next to \u201c{st.get('near', '')}\u201d"
    return (f"find {st.get('fmode', 'contains')} \u201c{st.get('keyword', '')}"
            f"\u201d" + (f" but not \u201c{st['not_kw']}\u201d"
                         if st.get("not_kw") else "")
            + f" · {w}" + ("" if st.get("whole", True) else " · in area"))


def show_find_overlay(root, matches, target, secs=4.0):
    """Draw numbered boxes on every match (target in green) for a while."""
    x0, y0, w, h = virtual_screen()
    key = "#ff00fe"
    ov = tk.Toplevel(root)
    ov.overrideredirect(True)
    ov.attributes("-topmost", True)
    try:
        ov.attributes("-transparentcolor", key)
    except Exception:
        pass
    ov.geometry(f"{w}x{h}+{x0}+{y0}")
    c = tk.Canvas(ov, bg=key, highlightthickness=0)
    c.pack(fill="both", expand=True)
    for k, m in enumerate(matches, 1):
        l, t, r, b = m["rect"]
        hit = m is target
        col = "#00c853" if hit else "#ff1744"
        c.create_rectangle(l - x0 - 3, t - y0 - 3, r - x0 + 3, b - y0 + 3,
                           outline=col, width=4 if hit else 3)
        c.create_rectangle(l - x0 - 3, t - y0 - 26, l - x0 + (110 if hit
                                                              else 30),
                           t - y0 - 3, fill=col, outline=col)
        c.create_text(l - x0 + 2, t - y0 - 15, anchor="w", fill="white",
                      font=(FONT, 11, "bold"),
                      text=f"{k}  ✔ click" if hit else str(k))
    ov.after(int(secs * 1000), ov.destroy)
    return ov


def text_matches(st, text):
    """Does text satisfy the step's rule?"""
    mode = st.get("mmode", "contains")
    pat = st.get("pattern", "")
    text = text or ""
    if mode in ("contains", "equals") and ("|" in pat or "\n" in pat):
        alts = kw_list(pat)
        one = dict(st)
        hits = []
        for a in alts:
            one["pattern"] = a
            hits.append(text_matches(one, text))
        return all(hits) if st.get("allw") else any(hits)
    if mode == "contains":
        return pat.lower() in text.lower() if pat else bool(text.strip())
    if mode == "equals":
        return " ".join(text.split()).lower() == " ".join(pat.split()).lower()
    if mode == "regex":
        try:
            return re.search(pat, text, re.I) is not None
        except re.error:
            return False
    if mode == "number":
        m = NUM_RE.search(text)
        if not m:
            return False
        try:
            v = float(m.group().replace(",", ""))
        except ValueError:
            return False
        n = fnum(st.get("num", 0))
        op = st.get("op", "=")
        return {"=": v == n, ">": v > n, "<": v < n, "≥": v >= n,
                "≤": v <= n}.get(op, False)
    return False


def all_steps(steps):
    """Every step, including the sub-steps inside groups."""
    for st in steps:
        yield st
        if st.get("type") == "group":
            yield from all_steps(st.get("steps", []))


def set_clipboard_text(text):
    """Put Unicode text on the Windows clipboard (works from any thread)."""
    from ctypes import wintypes as wt
    u, k = ctypes.windll.user32, ctypes.windll.kernel32
    u.OpenClipboard.argtypes = [wt.HWND]
    u.SetClipboardData.argtypes = [wt.UINT, wt.HANDLE]
    u.SetClipboardData.restype = wt.HANDLE
    k.GlobalAlloc.argtypes = [wt.UINT, ctypes.c_size_t]
    k.GlobalAlloc.restype = wt.HGLOBAL
    k.GlobalLock.argtypes = [wt.HGLOBAL]
    k.GlobalLock.restype = ctypes.c_void_p
    k.GlobalUnlock.argtypes = [wt.HGLOBAL]
    data = text.replace("\r\n", "\n").replace("\n", "\r\n").encode(
        "utf-16-le") + b"\0\0"
    for _ in range(20):
        if u.OpenClipboard(None):
            break
        time.sleep(0.05)
    else:
        raise RuntimeError("clipboard is busy")
    try:
        u.EmptyClipboard()
        h = k.GlobalAlloc(0x0002, len(data))          # GMEM_MOVEABLE
        ptr = k.GlobalLock(h)
        ctypes.memmove(ptr, data, len(data))
        k.GlobalUnlock(h)
        u.SetClipboardData(13, h)                      # CF_UNICODETEXT
    finally:
        u.CloseClipboard()


def pair_matches(mode, find, text):
    text = text or ""
    if mode == "equals":
        return " ".join(text.split()).lower() == " ".join(find.split()).lower()
    if mode == "regex":
        try:
            return re.search(find, text, re.I) is not None
        except re.error:
            return False
    return find.lower() in text.lower() if find else bool(text.strip())


def fill_placeholders(paste, read_text, variables=None):
    m = NUM_RE.search(read_text or "")
    out = (paste.replace("{read}", (read_text or "").strip())
           .replace("{number}", m.group().replace(",", "") if m else ""))
    for k, v in (variables or {}).items():
        out = out.replace("{" + k + "}", fmt(v))
    return out


# ---------------------------------------------------------------------
# variables and small formulas, e.g. "n", "n/10", "min(n, 50)"
# ---------------------------------------------------------------------
FORMULA_FUNCS = {"min": min, "max": max, "round": round, "abs": abs,
                 "floor": math.floor, "ceil": math.ceil,
                 # rand(1, 100): a random whole number from 1 to 100
                 "rand": lambda a, b=None: random.randint(
                     *sorted((int(a), int(b))) if b is not None
                     else (0, int(a)))}
_FORMULA_NODES = (ast.Expression, ast.BinOp, ast.UnaryOp, ast.Constant,
                  ast.Name, ast.Load, ast.Call, ast.Add, ast.Sub, ast.Mult,
                  ast.Div, ast.FloorDiv, ast.Mod, ast.USub, ast.UAdd)
VAR_RE = re.compile(r"^[A-Za-z_]\w*$")


def check_formula(expr):
    """Raise ValueError if expr is not a simple formula."""
    tree = ast.parse(expr.strip(), mode="eval")
    for node in ast.walk(tree):
        if not isinstance(node, _FORMULA_NODES):
            raise ValueError("only numbers, names and + - * / ( ) are allowed")
        if isinstance(node, ast.Call):
            if not (isinstance(node.func, ast.Name)
                    and node.func.id in FORMULA_FUNCS) or node.keywords:
                raise ValueError("allowed functions: min, max, round, floor, "
                                 "ceil, abs")
        if isinstance(node, ast.Constant) and not isinstance(
                node.value, (int, float)):
            raise ValueError("only numbers are allowed")
    return tree


def calc_formula(expr, variables):
    tree = check_formula(expr)
    variables = {k: v for k, v in variables.items()
                 if isinstance(v, (int, float))}
    for node in ast.walk(tree):
        if (isinstance(node, ast.Name) and node.id not in FORMULA_FUNCS
                and node.id not in variables):
            raise NameError(f"\u201c{node.id}\u201d has no number yet (add a "
                            f"Read step that saves it)")
    env = dict(FORMULA_FUNCS)
    env.update(variables)
    return eval(compile(tree, "<formula>", "eval"), {"__builtins__": {}}, env)


# ------------------------------------------------------------ your variables
APP_VARS = {}       # name -> value text (global + this project), for pickers
_RANGE_RE = re.compile(r"^\s*(-?\d+)\s*(?:-|\.\.|to)\s*(-?\d+)\s*$")


def var_values(v):
    """'0-10' -> 0,1,…,10 ; 'a, b, c' or one per line -> a,b,c ; else [v]"""
    v = str(v if v is not None else "")
    m = _RANGE_RE.match(v)
    if m:
        a, b = int(m.group(1)), int(m.group(2))
        if abs(b - a) <= 10000:
            step = 1 if b >= a else -1
            return [str(k) for k in range(a, b + step, step)]
    if "," in v or "\n" in v:
        out = [x.strip() for x in re.split(r"[,\n]", v)]
        return [x for x in out if x] or [""]
    return [v.strip()]


def var_num(v):
    """'5' -> 5, '2.5' -> 2.5, other text stays text."""
    t = str(v).strip().replace(",", "") if re.fullmatch(
        r"\s*-?[\d,]+(\.\d+)?\s*", str(v)) else str(v)
    try:
        return int(t)
    except ValueError:
        try:
            return float(t)
        except ValueError:
            return str(v)


def start_vars(gvars, pvars):
    """Values when a run starts: global, then this project's (wins)."""
    out = {}
    for d in (gvars or {}, pvars or {}):
        for k, v in d.items():
            if VAR_RE.match(k or ""):
                out[k] = var_num(var_values(v)[0])
    return out


def set_var_value(op, val, current, variables):
    """New value for a Set variable step.
    op: '=' (text / number), 'formula', '+', '-' (by val)."""
    if op in ("+", "-"):
        try:
            by = float(calc_formula(str(val or "1"), variables))
        except Exception:
            by = fnum(val, 1)
        cur = current if isinstance(current, (int, float)) else fnum(current)
        r = cur + by if op == "+" else cur - by
        return int(r) if float(r).is_integer() else round(r, 6)
    if op == "formula":
        r = calc_formula(str(val), variables)
        return int(r) if float(r).is_integer() else round(r, 6)
    return var_num(val)


_PH_RE = re.compile(r"\{([A-Za-z_]\w*)\}")


def resolve_vars(st, variables):
    """A copy of the step with {name} filled in from variables
    (sub-steps of a group are filled when they run)."""
    if not variables:
        return st

    def fill(x):
        if isinstance(x, str) and "{" in x:
            return _PH_RE.sub(lambda m: fmt(variables[m.group(1)])
                              if m.group(1) in variables else m.group(0), x)
        if isinstance(x, list):
            return [fill(y) for y in x]
        if isinstance(x, dict):
            return {k: (v if k == "steps" else fill(v)) for k, v in x.items()}
        return x
    new = {k: (v if k in ("steps", "type", "run", "accounts") else fill(v))
           for k, v in st.items()}
    if new == st:
        return st
    new["_pid"] = st.get("_pid", id(st))
    return new


def number_from(st, text):
    """The number a Read step saves: the first bracket group of a Regex
    if it holds a number, otherwise the first number in the text."""
    text = text or ""
    if st.get("mmode") == "regex" and st.get("pattern"):
        try:
            m = re.search(st["pattern"], text, re.I)
        except re.error:
            m = None
        if m:
            for g in m.groups():
                if g and NUM_RE.search(g):
                    text = g
                    break
    m = NUM_RE.search(text)
    if not m:
        return None
    try:
        v = float(m.group().replace(",", ""))
    except ValueError:
        return None
    return int(v) if v == int(v) else v


ACTIONS = ["Continue", "Go to step", "Next loop", "Stop", "Next sequence",
           "Go to sequence", "Run sequence & return", "Open project"]
IF_CHANCE = "🎲 chance %"
IF_OPS = ["=", "≠", ">", "<", "≥", "≤", "contains", IF_CHANCE]
READY_MODES = {"fallback": "Only if the AI fails",
               "first": "Ready replies first, else the AI",
               "only": "Ready replies only (no AI)"}


def ready_text(st):
    """Ready replies as editable text: one rule per line,
    words => reply 1 || reply 2      (* => … is the default)"""
    out = [f"{r_['words']} => " + " || ".join(r_.get("replies") or [])
           for r_ in st.get("ready") or []]
    if st.get("ready_default"):
        out.append("* => " + " || ".join(st["ready_default"]))
    return "\n".join(out)


def ready_parse(text):
    """The text above -> (rules, default). Raises ValueError."""
    rules, dflt = [], []
    for n, line in enumerate(str(text or "").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=>" not in line:
            raise ValueError(f"ready replies line {n}: write  words => reply")
        w, r_ = line.split("=>", 1)
        reps_ = [x.strip().replace("\\n", "\n") for x in r_.split("||")
                 if x.strip()]
        if not reps_:
            raise ValueError(f"ready replies line {n}: no reply after =>")
        if w.strip() == "*":
            dflt += reps_
        elif not w.strip():
            raise ValueError(f"ready replies line {n}: words before =>")
        else:
            rules.append({"words": w.strip(), "replies": reps_})
    return rules, dflt


def ready_pick(st, text):
    """🤖 Ready replies: the first rule whose words are in the text wins
    (a | b | c = any of them); a random one of its replies is used.
    Returns (reply, why) or ("", "")."""
    low = str(text or "").lower()
    for r_ in st.get("ready") or []:
        words = [w.strip().lower() for w in re.split(r"[|\n]",
                                                     r_.get("words", ""))
                 if w.strip()]
        reps_ = [x for x in r_.get("replies") or [] if str(x).strip()]
        if reps_ and any(w in low for w in words):
            return random.choice(reps_), "ready reply: " + words[0]
    dflt = [x for x in st.get("ready_default") or [] if str(x).strip()]
    if dflt:
        return random.choice(dflt), "ready reply: default"
    return "", ""


def if_check(left, op, right):
    """Compare a variable with a value (numbers if both are numbers)."""
    a, b = var_num(left), var_num(right)
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        pass
    else:
        a = str(left).strip().lower()
        b = str(right).strip().lower()
    if op == "contains":
        return str(b) in str(a)
    try:
        return {"=": a == b, "≠": a != b, ">": a > b, "<": a < b,
                "≥": a >= b, "≤": a <= b}[op]
    except TypeError:
        return False
WHEN_DONE = ["Stop", "Next sequence", "Go to sequence", "Open project"]


def rule_text(st):
    mm = st.get("mmode", "contains")
    if mm == "number":
        return f"number {st.get('op', '=')} {fmt(st.get('num', 0))}"
    pat = st.get("pattern", "")
    if mm == "contains" and not pat:
        return "any text"
    return f"{mm} \u201c{pat}\u201d"


def set_text(sp):
    nm_, o, v = sp.get("var", "?"), sp.get("op", "="), sp.get("value", "")
    if o in ("+", "-") and str(v).strip() == "1":
        return f"{nm_}{o}{o}"
    return {"+": f"{nm_} += {v}", "-": f"{nm_} -= {v}"}.get(o, f"{nm_} = {v}")


def action_text(st, ok):
    sp = st.get("yes_set" if ok else "no_set")
    pre = f"{set_text(sp)}, then " if sp and sp.get("var") else ""
    return pre + _action_text(st, ok)


def _action_text(st, ok):
    a = st.get("on_yes" if ok else "on_no", "Continue")
    if a == "Go to step":
        return f"go to step {st.get('yes_step' if ok else 'no_step', 1)}"
    if a == "Go to sequence":
        return f"go to \u201c{st.get('yes_seq' if ok else 'no_seq', '?')}\u201d"
    if a == "Run sequence & return":
        return (f"run \u201c{st.get('yes_seq' if ok else 'no_seq', '?')}"
                f"\u201d & come back")
    if a == "Open project":
        return (f"open project \u201c"
                f"{st.get('yes_project' if ok else 'no_project', '?')}\u201d")
    return a.lower()


# ====================================================================
# touch widgets
# ====================================================================
def big_button(master, text, command, bg=BLUE, abg="#6366f1", size=13,
               padx=14, pady=10):
    return _hover(tk.Button(master, text=text, command=command, bg=bg,
                            fg="white", activebackground=abg,
                            activeforeground="white", bd=0, relief="flat",
                            highlightthickness=0,
                            font=(FONT, sz(size), "bold"),
                            padx=sz(padx), pady=sz(pady), cursor="hand2"))


def soft_button(master, text, command, size=12, padx=10, pady=9):
    return _hover(tk.Button(master, text=text, command=command,
                            bg="#e9edfb", fg="#3730a3",
                            activebackground="#dbe2fb",
                            activeforeground="#312e81", bd=0, relief="flat",
                            highlightthickness=0,
                            font=(FONT, sz(size), "bold"),
                            padx=sz(padx), pady=sz(pady), cursor="hand2"))


class NumField(tk.Frame):
    """[ - ] [ 12 ] [ + ]  - easy to use with a finger."""

    def __init__(self, master, var, step=1.0, minv=0.0, maxv=999999.0,
                 width=5):
        super().__init__(master, bg=master["bg"] if "bg" in master.keys()
                         else "#f4f6fd")
        self.var, self.step, self.minv, self.maxv = var, step, minv, maxv
        soft_button(self, "−", lambda: self.add(-step), size=14, padx=12,
                    pady=2).pack(side="left")
        tk.Entry(self, textvariable=var, width=width, justify="center",
                 font=(FONT, sz(14)), **FIELD
                 ).pack(side="left", padx=4, ipady=sz(6))
        soft_button(self, "+", lambda: self.add(step), size=14, padx=12,
                    pady=2).pack(side="left")

    def add(self, d):
        v = min(self.maxv, max(self.minv, fnum(self.var.get()) + d))
        self.var.set(fmt(v))


class Toggle(tk.Button):
    """Big on/off switch-button bound to a BooleanVar."""

    def __init__(self, master, text, var):
        super().__init__(master, command=self.flip, bd=0, relief="flat",
                         font=(FONT, sz(12), "bold"), padx=sz(14), pady=sz(8),
                         anchor="w", fg="white", activeforeground="white",
                         cursor="hand2")
        self.label, self.var = text, var
        var.trace_add("write", lambda *a: self.draw())
        self.draw()

    def flip(self):
        self.var.set(not self.var.get())

    def draw(self):
        on = bool(self.var.get())
        self.config(text=("✔  ON   " if on else "✖  OFF  ") + self.label,
                    bg=GREEN if on else "#a5b0c4",
                    activebackground=GREEN_A if on else "#94a3b8")


class Choice(tk.Frame):
    """A row/grid of big buttons; one is selected (bound to a StringVar)."""

    def __init__(self, master, var, options, cols=3, size=12, labels=None):
        super().__init__(master, bg=master["bg"] if "bg" in master.keys()
                         else "#f4f6fd")
        self.var, self.btns = var, {}
        for i, opt in enumerate(options):
            b = tk.Button(self, text=(labels[i] if labels else opt), bd=0,
                          relief="flat",
                          font=(FONT, sz(size), "bold"), padx=sz(10),
                          pady=sz(9),
                          cursor="hand2",
                          command=lambda o=opt: self.var.set(o))
            b.grid(row=i // cols, column=i % cols, sticky="ew", padx=2,
                   pady=2)
            self.btns[opt] = b
        for c in range(cols):
            self.columnconfigure(c, weight=1, uniform="c")
        var.trace_add("write", lambda *a: self.draw())
        self.draw()

    def draw(self):
        for opt, b in self.btns.items():
            sel = opt == self.var.get()
            b.config(bg=BLUE if sel else "#e9edfb",
                     fg="white" if sel else "#3730a3",
                     activebackground="#6366f1" if sel else "#dbe2fb",
                     activeforeground="white" if sel else "#1e293b")


class Dialog(tk.Toplevel):
    """Base for big, touch-friendly dialogs."""

    BG = "#f4f6fd"

    def __init__(self, parent, title):
        super().__init__(parent)
        self.parent = parent
        self.title(title)
        self.configure(bg=self.BG)
        self.attributes("-topmost", True)    # step windows: short, keep in view
        self.result = None
        self.foot = tk.Frame(self, bg=self.BG, padx=16, pady=12)
        self.foot.pack(side="bottom", fill="x")    # OK/Cancel always visible
        gradient_strip(self, 5).pack(side="top", fill="x")
        topbar = tk.Frame(self, bg=self.BG, padx=16, pady=(8))
        topbar.pack(side="top", fill="x")
        keyboard_button(topbar, size=12).pack(side="right")
        self.zoom_btn = soft_button(topbar, "⛶ Bigger", self.toggle_zoom,
                                    size=11, padx=10, pady=6)
        self.zoom_btn.pack(side="right", padx=(0, 6))
        self.resizable(True, True)
        self._sized = False
        self._natural = None
        # scrollable body (drag with a finger, scrollbar or mouse wheel)
        self.vsb = ttk.Scrollbar(self, orient="vertical")
        self.canvas = tk.Canvas(self, bg=self.BG, highlightthickness=0,
                                yscrollcommand=self.vsb.set)
        self.vsb.config(command=self.canvas.yview)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.body = tk.Frame(self.canvas, bg=self.BG, padx=16, pady=10)
        self._win = self.canvas.create_window(0, 0, window=self.body,
                                              anchor="nw")
        self.body.bind("<Configure>", self._resize)
        self.canvas.bind("<Configure>", self._resize)
        self.bind("<ButtonPress-1>", self._press, add="+")
        self.bind("<B1-Motion>", self._motion, add="+")
        self.bind("<MouseWheel>", lambda e: self.canvas.yview_scroll(
            int(-e.delta / 120), "units"), add="+")
        self._y0, self._f0, self._drag = 0, 0.0, False

    def _resize(self, e=None):
        bw = self.body.winfo_reqwidth()
        bh = self.body.winfo_reqheight()
        if not self._sized:
            avail = (self.winfo_screenheight() - 80
                     - self.foot.winfo_reqheight())
            ch = max(150, min(bh, avail))
            self.canvas.config(width=bw, height=ch)
        else:
            # the window was sized (by you or remembered): fill it, and
            # only grow the width if something would be cut off
            cw = self.canvas.winfo_width()
            try:
                zoomed = self.state() == "zoomed"
            except tk.TclError:
                zoomed = False
            if cw > 1 and cw < bw - 2 and not zoomed:
                self.geometry(f"{self.winfo_width() + bw - cw}x"
                              f"{self.winfo_height()}")
            ch = max(1, self.canvas.winfo_height())
        cw = max(bw, self.canvas.winfo_width())
        self.canvas.itemconfig(self._win, width=cw)
        self.canvas.config(scrollregion=(0, 0, cw, bh))
        if bh > ch + 2:
            if not self.vsb.winfo_ismapped():
                self.vsb.pack(side="right", fill="y", before=self.canvas)
        elif self.vsb.winfo_ismapped():
            self.vsb.pack_forget()
            self.canvas.yview_moveto(0)

    def _press(self, e):
        self._y0, self._f0, self._drag = (e.y_root, self.canvas.yview()[0],
                                          False)

    def _motion(self, e):
        dy = e.y_root - self._y0
        if self._drag or abs(dy) > 12:
            self._drag = True
            bh = max(1, self.body.winfo_reqheight())
            self.canvas.yview_moveto(max(0.0, self._f0 - dy / bh))

    def label(self, master, text, size=12, bold=True, fg="#1e293b"):
        return tk.Label(master, text=text, bg=self.BG, fg=fg, anchor="w",
                        justify="left",
                        font=(FONT, sz(size), "bold" if bold else "normal"))

    def footer(self):
        f = self.foot
        big_button(f, "✔  OK", self.ok, bg=GREEN, abg=GREEN_A, size=14,
                   pady=12).pack(side="left", fill="x", expand=True,
                                 padx=(0, 6))
        big_button(f, "Cancel", self.destroy, bg=GREY, abg="#a5b4c8",
                   size=14, pady=12).pack(side="left", fill="x",
                                          expand=True)

    def toggle_zoom(self):
        try:
            if self.state() == "zoomed":
                self.state("normal")
                self.zoom_btn.config(text="⛶ Bigger")
            else:
                self.state("zoomed")
                self.zoom_btn.config(text="⛶ Smaller")
        except tk.TclError:
            pass

    def destroy(self):
        """Remember the size if you changed it."""
        try:
            if self._sized and self._natural:
                key = type(self).__name__
                if self.state() == "zoomed":
                    old = DIALOG_SIZES.get(key, list(self._natural))
                    DIALOG_SIZES[key] = [old[0], old[1], True]
                else:
                    w, h = self.winfo_width(), self.winfo_height()
                    if (abs(w - self._natural[0]) > 8 or
                            abs(h - self._natural[1]) > 8 or
                            key in DIALOG_SIZES):
                        DIALOG_SIZES[key] = [w, h, False]
        except Exception:
            pass
        super().destroy()

    def run(self):
        self.update_idletasks()
        self._resize()
        self.update_idletasks()
        w, h = self.winfo_reqwidth(), self.winfo_reqheight()
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        saved = DIALOG_SIZES.get(type(self).__name__)
        zoom = False
        if saved:
            w = min(max(int(saved[0]), w), sw)
            h = min(max(int(saved[1]), 250), sh - 40)
            zoom = bool(saved[2]) if len(saved) > 2 else False
        self._natural = (w, h)
        self.geometry(f"{w}x{h}+{max(0, (sw - w) // 2)}"
                      f"+{max(0, min((sh - h) // 3, sh - h - 60))}")
        self._sized = True
        self.minsize(min(w, sz(420)), sz(260))
        if zoom:
            self.toggle_zoom()
        self.after(50, self._resize)
        if DIALOG_TEST.get("zoom") and not zoom:
            self.after(300, self.toggle_zoom)
        if DIALOG_TEST.get("scroll") is not None:
            self.after(900, lambda: self.canvas.yview_moveto(
                DIALOG_TEST["scroll"]))
        self.grab_set()
        self.wait_window()
        if isinstance(self.parent, Dialog):      # back to the dialog below
            try:
                self.parent.grab_set()
                self.parent.lift()
            except Exception:
                pass
        return self.result

    def chain(self):
        """This dialog, the dialogs under it, and the main window."""
        wins, w = [self], self.parent
        while w is not None:
            wins.append(w)
            w = w.parent if isinstance(w, Dialog) else None
        return wins

    def pick_into(self, xvar, yvar):
        self.grab_release()
        wins = self.chain()

        def done(x, y):
            if x is not None:
                xvar.set(str(int(x)))
                yvar.set(str(int(y)))
            for w in reversed(wins[1:]):
                w.deiconify()
            self.deiconify()
            self.lift()
            self.grab_set()

        pick_on_screen(wins[-1], done, hide=wins)

    def draw_box_into(self, xv, yv, awv, ahv, after=None):
        """Drag a box on screen; store its centre and size."""
        self.grab_release()
        wins = self.chain()

        def done(box):
            if box:
                l, t, r, b = box
                xv.set(str(int((l + r) / 2)))
                yv.set(str(int((t + b) / 2)))
                awv.set(str(int(r - l)))
                ahv.set(str(int(b - t)))
                if after:
                    after()
            for w in reversed(wins[1:]):
                w.deiconify()
            self.deiconify()
            self.lift()
            self.grab_set()

        draw_box_on_screen(wins[-1], done, hide=wins)

    def show_box(self, xv, yv, awv, ahv):
        cx, cy = fnum(xv.get()), fnum(yv.get())
        aw, ah = fnum(awv.get(), 300), fnum(ahv.get(), 60)
        wins = self.chain()
        for w in wins:
            w.withdraw()
        show_box_overlay(wins[-1], (cx - aw / 2, cy - ah / 2, cx + aw / 2,
                                    cy + ah / 2), 2.5)

        def back():
            for w in reversed(wins):
                w.deiconify()
            self.lift()

        self.after(2600, back)

    def box_buttons(self, master, after=None, size=12):
        """[ ▭ Draw box ] [ 👁 Show box ] row bound to x/y/aw/ah."""
        row = tk.Frame(master, bg=self.BG)
        big_button(row, "▭  Draw box on screen",
                   lambda: self.draw_box_into(self.x, self.y, self.aw,
                                              self.ah, after),
                   bg="#0891b2", abg="#06b6d4", size=size, pady=8
                   ).pack(side="left", fill="x", expand=True, padx=(0, 4))
        soft_button(row, "👁 Show box",
                    lambda: self.show_box(self.x, self.y, self.aw, self.ah),
                    size=size - 1).pack(side="left")
        return row

    def wait_row(self, master, amin, amax, text="Then wait (sec):"):
        r = tk.Frame(master, bg=self.BG)
        self.label(r, text).pack(anchor="w")
        rr = tk.Frame(r, bg=self.BG)
        rr.pack(anchor="w", pady=(2, 0))
        NumField(rr, amin, step=0.5).pack(side="left")
        self.label(rr, "  to  ", bold=False).pack(side="left")
        NumField(rr, amax, step=0.5).pack(side="left")
        return r

    def browser_rows(self, master, opts):
        """Open in: Default / Chrome / Edge, profile, new window, private."""
        self.b_browser = tk.StringVar(value=opts.get("browser") or
                                      "Default browser")
        self.b_dir = opts.get("profile_dir", "")
        self.b_name = tk.StringVar(value=opts.get("profile_name", ""))
        self.b_new = tk.BooleanVar(value=bool(opts.get("new_window")))
        self.b_priv = tk.BooleanVar(value=bool(opts.get("private")))
        self.b_max = tk.BooleanVar(value=bool(opts.get("maximize", True)))
        f = tk.Frame(master, bg=self.BG)
        self.label(f, "Open in:").pack(anchor="w", pady=(8, 0))
        Choice(f, self.b_browser, ["Default browser", "Chrome", "Edge",
                                   "{browser}"],
               cols=4).pack(fill="x", pady=(2, 4))
        self.b_more = tk.Frame(f, bg=self.BG)
        pr = tk.Frame(self.b_more, bg=self.BG)
        pr.pack(fill="x")
        self.label(pr, "Profile: ").pack(side="left")
        self.b_prof_btn = soft_button(pr, "", self.pick_profile, size=12)
        self.b_prof_btn.pack(side="left", fill="x", expand=True)
        Toggle(f, "⛶ Open maximized (full size window)", self.b_max
               ).pack(fill="x", pady=(0, 4))
        Toggle(self.b_more, "Open in a new window", self.b_new
               ).pack(fill="x", pady=(4, 0))
        Toggle(self.b_more, "Incognito / InPrivate", self.b_priv
               ).pack(fill="x", pady=(4, 0))
        self.b_info = self.label(self.b_more, "", size=10, bold=False,
                                 fg="#666")
        self.b_info.pack(anchor="w")

        def draw(*a):
            br = self.b_browser.get()
            if br == "{browser}":
                self.b_more.pack(fill="x")
                self.b_prof_btn.config(
                    text=f"👤  {self.b_name.get() or 'Last used profile'}  ▾")
                self.b_info.config(text="Browser comes from your variable "
                                   "{browser} (Chrome or Edge). Profile: "
                                   "tap above → From a variable.")
            elif br in BROWSERS:
                self.b_more.pack(fill="x")
                self.b_prof_btn.config(
                    text=f"👤  {self.b_name.get() or 'Last used profile'}  ▾")
                exe = browser_exe(br)
                self.b_info.config(text=f"Found: {exe}" if exe else
                                   f"{br} was not found on this PC - the "
                                   f"default browser will be used.")
            else:
                self.b_more.pack_forget()

        self.b_draw = draw
        self.b_browser.trace_add("write", lambda *a: (self._clear_profile(),
                                                      draw()))
        self.b_name.trace_add("write", draw)
        draw()
        return f

    def _clear_profile(self):
        self.b_dir = ""
        self.b_name.set("")

    def pick_profile(self):
        br = self.b_browser.get()
        profs = browser_profiles(br) if br in BROWSERS else []
        vnames = sorted(APP_VARS, key=str.lower)
        if br == "{browser}" or (vnames and ChoicePicker(
                self, "Profile", "Profile from:",
                ["A profile on this PC", "From a variable"],
                "A profile on this PC").run() == "From a variable"):
            if not vnames:
                messagebox.showinfo("Profile", "Make a variable first (🏷 Vars),"
                                    " e.g. profile = Profile 2", parent=self)
                return
            r_ = ChoicePicker(self, "Profile from variable", "Which variable "
                              "has the profile name?", vnames).run()
            if r_:
                self.b_dir = "{" + r_ + "}"
                self.b_name.set("{" + r_ + "}")
            return
        if not profs:
            messagebox.showinfo("Profiles", f"No {br} profiles were found on "
                                "this PC. It will open in the last used "
                                "profile.", parent=self)
            return
        names = ["Last used profile"] + [f"{nm}  [{d}]" for d, nm in profs]
        cur = next((f"{nm}  [{d}]" for d, nm in profs if d == self.b_dir),
                   "Last used profile")
        r = ChoicePicker(self, "Choose profile", f"{br} profiles on this PC:",
                         names, cur).run()
        if not r:
            return
        if r == "Last used profile":
            self.b_dir = ""
            self.b_name.set("")
        else:
            d, nm = profs[names.index(r) - 1]
            self.b_dir = d
            self.b_name.set(nm)

    def browser_opts(self):
        br = self.b_browser.get()
        mx = self.b_max.get()
        if br == "{browser}":
            return {"browser": "{browser}", "profile_dir": self.b_dir,
                    "profile_name": self.b_name.get(),
                    "new_window": self.b_new.get(),
                    "private": self.b_priv.get(), "maximize": mx}
        if br not in BROWSERS:
            return {"browser": "", "profile_dir": "", "profile_name": "",
                    "new_window": False, "private": False, "maximize": mx}
        return {"browser": br, "profile_dir": self.b_dir,
                "profile_name": self.b_name.get(),
                "new_window": self.b_new.get(), "private": self.b_priv.get(),
                "maximize": mx}

    def url_row(self, master, var):
        r = tk.Frame(master, bg=self.BG)
        self.label(r, "Link (web address):").pack(anchor="w")
        e = tk.Entry(r, textvariable=var, font=(FONT, sz(14)), relief="solid",
                     bd=1, width=34)
        e.pack(fill="x", ipady=sz(8), pady=(2, 6))
        b = tk.Frame(r, bg=self.BG)
        b.pack(fill="x")

        def paste():
            try:
                var.set(self.clipboard_get().strip())
            except Exception:
                pass

        soft_button(b, "📋 Paste", paste).pack(side="left", padx=(0, 6))
        soft_button(b, "⌨ Keyboard",
                    lambda: (e.focus_set(), open_touch_keyboard())
                    ).pack(side="left", padx=(0, 6))
        soft_button(b, "✖ Clear", lambda: var.set("")).pack(side="left")

        def gmail():
            res = GmailDialog(self, var.get()).run()
            if res:
                var.set(res)

        big_button(b, "✉  Gmail search", gmail, bg="#e11d48",
                   abg="#b71c1c", size=11, pady=6
                   ).pack(side="right")
        self._gmail_open = gmail
        return r





STEP_TYPES = ("click", "key", "link", "wait", "read", "paste", "group",
              "find", "count", "set", "if", "ai")


def readable_lines(steps, prefix="", indent=""):
    out = []
    for i, st in enumerate(steps, 1):
        sid = f"{prefix}{i}"
        nm = st.get("name") or ""
        a, b = fnum(st.get("amin", 0)), fnum(st.get("amax", 0))
        wait = f"   ⏱ then wait {fmt(a)}" + (f"-{fmt(b)}" if b != a else "") \
            + " s" if (a or b) else ""
        once = "   (only once)" if st.get("run") == "once" else ""
        out.append(f"{indent}{sid}. " + (f"[{nm}]  " if nm else "")
                   + describe(st) + wait + once)
        if st.get("type") == "group":
            out += readable_lines(st.get("steps", []), sid + ".",
                                  indent + "      ")
    return out


def check_steps(steps, where="step"):
    if not isinstance(steps, list):
        raise ValueError(f"{where}s must be a list [ … ]")
    for i, st in enumerate(steps, 1):
        if not isinstance(st, dict):
            raise ValueError(f"{where} {i} must be {{ … }}")
        if st.get("type") not in STEP_TYPES:
            raise ValueError(f"{where} {i}: \u201ctype\u201d must be one of "
                             + ", ".join(STEP_TYPES))
        if st["type"] == "group":
            check_steps(st.get("steps", []), f"{where} {i} sub-step")


class ScriptDialog(Dialog):
    """See / copy / paste / edit the steps as text (like iMacros)."""

    def __init__(self, app):
        super().__init__(app.root, "Script view")
        self.app = app
        app._sync_loops()
        b = self.body
        self.label(b, "📝  Steps as text", size=15).pack(anchor="w")
        self.label(b, "Readable = easy to read.  JSON = the real steps: "
                      "copy, paste, change and tap ✔ Apply.", size=10,
                   bold=False, fg="#555").pack(anchor="w")
        self.what = tk.StringVar(value="Whole project" if getattr(
            app.args, "open_script", "") == "project" else "This sequence")
        self.view = tk.StringVar(value="Readable")
        Choice(b, self.what, ["This sequence", "Whole project"], cols=2,
               size=11).pack(fill="x", pady=(8, 2))
        Choice(b, self.view, ["Readable", "JSON (edit)"], cols=2,
               size=11).pack(fill="x", pady=(2, 6))
        tf = tk.Frame(b, bg=self.BG)
        tf.pack(fill="both", expand=True)
        self.txt = tk.Text(tf, width=86, height=20, wrap="none",
                           font=("Consolas", sz(11)), undo=True, **FIELD)
        ys = ttk.Scrollbar(tf, orient="vertical", command=self.txt.yview)
        xs = ttk.Scrollbar(tf, orient="horizontal", command=self.txt.xview)
        self.txt.configure(yscrollcommand=ys.set, xscrollcommand=xs.set)
        self.txt.grid(row=0, column=0, sticky="nsew")
        ys.grid(row=0, column=1, sticky="ns")
        xs.grid(row=1, column=0, sticky="ew")
        tf.rowconfigure(0, weight=1)
        tf.columnconfigure(0, weight=1)
        g = tk.Frame(b, bg=self.BG)
        g.pack(fill="x", pady=(6, 0))
        for i, (t, cmd) in enumerate((("📋 Copy all", self.copy),
                                      ("📋 Paste", self.paste),
                                      ("✔ Check", self.check),
                                      ("💾 Save file", self.save_file),
                                      ("📥 Open file", self.open_file),
                                      ("⌨", lambda: (self.txt.focus_set(),
                                                    open_touch_keyboard())))):
            soft_button(g, t, cmd, size=10, padx=4).grid(
                row=0, column=i, sticky="ew", padx=2)
            g.columnconfigure(i, weight=1, uniform="s")
        self.info = self.label(b, "", size=10, bold=False, fg="#059669")
        self.info.pack(anchor="w", pady=(4, 0))
        self.what.trace_add("write", lambda *a: self.show())
        self.view.trace_add("write", lambda *a: self.show())
        self.show()
        self.footer()
        self.foot.winfo_children()[0].config(text="✔  Apply")

    # data -----------------------------------------------------------
    def data(self):
        if self.what.get() == "This sequence":
            q = self.app.seqs[self.app.cur]
            return json.loads(json.dumps(q))
        return {"vars": dict(self.app.pvars),
                "seqs": json.loads(json.dumps(self.app.seqs))}

    def show(self):
        d = self.data()
        if self.view.get() == "Readable":
            if "seqs" in d:
                lines = []
                if d.get("vars"):
                    lines.append("🏷 Variables: " + ",  ".join(
                        f"{k} = {v}" for k, v in d["vars"].items()))
                    lines.append("")
                for k, q in enumerate(d["seqs"], 1):
                    lines += self._seq_lines(q, k)
            else:
                lines = self._seq_lines(d, self.app.cur + 1)
            text = "\n".join(lines)
            self.txt.config(state="normal")
            self.txt.delete("1.0", "end")
            self.txt.insert("1.0", text)
            self.txt.config(state="disabled", bg="#f8fafc")
            self.info.config(text="Readable view (read only). Switch to JSON "
                                  "to change steps.", fg="#555")
        else:
            self.txt.config(state="normal", bg="white")
            self.txt.delete("1.0", "end")
            self.txt.insert("1.0", json.dumps(d, indent=2,
                                              ensure_ascii=False))
            self.txt.edit_reset()
            self.info.config(text="JSON view - you can edit, paste, then tap "
                                  "✔ Apply.", fg="#555")

    def _seq_lines(self, q, k):
        rep_ = q.get("loops", "0")
        rep_ = "forever" if str(rep_) in ("0", "") else f"{rep_} times"
        then = {"next": "→ next sequence",
                "goto": f"→ sequence {q.get('then_seq', '?')}",
                "project": f"→ open project {q.get('then_project', '?')}"
                }.get(q.get("then"), "stop")
        head = (f"📂 SEQUENCE {k}: {q.get('name', '')}   (repeat {rep_}, "
                f"when finished: {then})")
        return [head, "─" * min(len(head), 70)] + \
            readable_lines(q.get("steps", [])) + [""]

    def parse(self):
        if self.view.get() == "Readable":
            return None
        raw = self.txt.get("1.0", "end").strip()
        d = json.loads(raw)
        if self.what.get() == "This sequence":
            if isinstance(d, list):
                d = {"steps": d}
            if not isinstance(d, dict) or "steps" not in d:
                raise ValueError("needs { \"name\": …, \"steps\": [ … ] }")
            check_steps(d["steps"])
        else:
            if isinstance(d, list):
                d = {"seqs": d}
            if not isinstance(d, dict) or not d.get("seqs"):
                raise ValueError("needs { \"seqs\": [ … ] }")
            for k, q in enumerate(d["seqs"], 1):
                if not isinstance(q, dict) or "steps" not in q:
                    raise ValueError(f"sequence {k} needs \"steps\"")
                q.setdefault("name", f"Sequence {k}")
                q.setdefault("loops", "0")
                check_steps(q["steps"], f"sequence {k}, step")
        return d

    def check(self):
        try:
            d = self.parse()
            if d is None:
                self.info.config(text="Switch to JSON (edit) to check.",
                                 fg="#555")
                return
            n = (len(d["steps"]) if "steps" in d
                 else sum(len(q["steps"]) for q in d["seqs"]))
            self.info.config(text=f"✔ Looks good ({n} steps)", fg="#059669")
        except Exception as e:
            self.info.config(text=f"✖ {e}", fg=RED)

    def copy(self):
        self.clipboard_clear()
        self.clipboard_append(self.txt.get("1.0", "end").rstrip())
        self.info.config(text="✔ Copied - paste it in a message, a note, "
                              "or another KeyPresser", fg="#059669")

    def paste(self):
        try:
            t = self.clipboard_get()
        except Exception:
            t = ""
        if not t.strip():
            self.info.config(text="✖ Clipboard is empty", fg=RED)
            return
        if self.view.get() == "Readable":
            self.view.set("JSON (edit)")
        try:
            d = json.loads(t)
            if isinstance(d, dict) and "seqs" in d:
                self.what.set("Whole project")
            elif isinstance(d, (dict, list)):
                self.what.set("This sequence")
        except Exception:
            pass
        self.txt.config(state="normal")
        self.txt.delete("1.0", "end")
        self.txt.insert("1.0", t)
        self.check()

    def save_file(self):
        path = filedialog.asksaveasfilename(
            parent=self, title="Save as text", defaultextension=".json",
            initialfile=("steps.json" if self.view.get() != "Readable"
                         else "steps.txt"),
            filetypes=[("JSON", "*.json"), ("Text", "*.txt")])
        if path:
            with open(path, "w", encoding="utf-8") as f:
                f.write(self.txt.get("1.0", "end"))
            self.info.config(text=f"✔ Saved {os.path.basename(path)}",
                             fg="#059669")

    def open_file(self):
        path = filedialog.askopenfilename(
            parent=self, title="Open steps", filetypes=[("JSON", "*.json"),
                                                        ("All", "*.*")])
        if path:
            with open(path, encoding="utf-8") as f:
                t = f.read()
            self.view.set("JSON (edit)")
            self.txt.config(state="normal")
            self.txt.delete("1.0", "end")
            self.txt.insert("1.0", t)
            self.check()

    def ok(self):
        try:
            d = self.parse()
        except Exception as e:
            self.info.config(text=f"✖ Not applied: {e}", fg=RED)
            return
        self.result = (self.what.get(), d)
        self.destroy()

APP_REF = []


def ai_source_text(st, variables):
    """The text the AI step should read: screen box / whole screen / text."""
    src = st.get("ai_src", "box")
    if src == "text":
        t = st.get("ai_text", "")
        return _PH_RE.sub(lambda m: fmt(variables[m.group(1)])
                          if m.group(1) in variables else m.group(0), t)
    if src == "whole":
        vx, vy, vw, vh = virtual_screen()
        t = _ocr_text(vx, vy, vw, vh)
    else:
        x, y = int(st.get("x", 0)), int(st.get("y", 0))
        w, h = int(st.get("aw", 600)), int(st.get("ah", 300))
        t = _ocr_text(int(x - w / 2), int(y - h / 2), w, h)
    t = (t or "").strip()
    if not t:
        raise RuntimeError("no text found on the screen")
    return t


class ConnectDialog(Dialog):
    """☁ Connect this PC to your KeyPresser server."""

    def __init__(self, app):
        super().__init__(app.root, "Connect to server")
        self.app = app
        b = self.body
        self.url = tk.StringVar(value=REMOTE["url"])
        self.tok = tk.StringVar(value=REMOTE["token"])
        self.on = tk.BooleanVar(value=REMOTE["on"])
        self.keys = tk.BooleanVar(value=REMOTE["keys"])
        self.label(b, "☁  Connect to your server", size=15).pack(anchor="w")
        self.label(b, "Your server shows this PC, and can start / stop / "
                      "restart KeyPresser and see the screen when ⚡ Live.",
                   size=10, bold=False, fg="#555").pack(anchor="w")
        self.label(b, "Server address:").pack(anchor="w", pady=(10, 0))
        tk.Entry(b, textvariable=self.url, font=(FONT, sz(13)), width=40,
                 **FIELD).pack(fill="x", ipady=sz(5))
        self.label(b, "Example: https://kp.yourserver.com  or  "
                      "http://192.168.1.10:5055", size=10, bold=False,
                   fg="#666").pack(anchor="w")
        self.label(b, "This PC's token (from the server → ➕ Add PC):").pack(
            anchor="w", pady=(10, 0))
        tr = tk.Frame(b, bg=self.BG)
        tr.pack(fill="x")
        self.te = tk.Entry(tr, textvariable=self.tok, show="•",
                           font=(FONT, sz(13)), **FIELD)
        self.te.pack(side="left", fill="x", expand=True, ipady=sz(5))

        def paste():
            try:
                self.tok.set(self.clipboard_get().strip())
            except Exception:
                pass
        soft_button(tr, "📋", paste, size=11, padx=8).pack(side="left",
                                                          padx=(4, 0))
        soft_button(tr, "👁", lambda: self.te.config(
            show="" if self.te.cget("show") else "•"), size=11, padx=8
                    ).pack(side="left", padx=(4, 0))
        Toggle(b, "Connected (send status, accept commands)", self.on
               ).pack(fill="x", pady=(12, 4))
        Toggle(b, "Allow remote keyboard & click (from ⚡ Live)", self.keys
               ).pack(fill="x", pady=(0, 4))
        self.label(b, "Off = the server can only control KeyPresser itself "
                      "(start, stop, projects …), not type or click.",
                   size=10, bold=False, fg="#666").pack(anchor="w")
        soft_button(b, "✔ Test connection", self.test).pack(anchor="w",
                                                           pady=(10, 0))
        self.info = self.label(b, "", size=10, bold=False)
        self.info.pack(anchor="w", pady=(4, 0))
        r = app.remote
        if r and r.connected:
            self.info.config(text="🟢 connected now", fg="#059669")
        elif r and r.err:
            self.info.config(text=f"✖ {r.err}", fg=RED)
        self.footer()

    def test(self):
        old = dict(REMOTE)
        REMOTE.update(url=self.url.get().strip(), token=self.tok.get().strip())
        self.info.config(text="⏳ connecting…", fg="#555")
        self.update()
        try:
            _rhttp("POST", "/api/hb", dict(self.app.rsnap), timeout=10)
            self.info.config(text="✔ The server answered - it works",
                             fg="#059669")
        except Exception as e:
            self.info.config(text=f"✖ {e}", fg=RED)
        REMOTE.update(old)

    def ok(self):
        self.result = {"url": self.url.get().strip(),
                       "token": self.tok.get().strip(), "on": self.on.get(),
                       "keys": self.keys.get()}
        self.destroy()


class GeminiKeyDialog(Dialog):
    def __init__(self, parent):
        super().__init__(parent, "Gemini key")
        b = self.body
        self.k = tk.StringVar(value=GEMINI["key"])
        self.label(b, "🔑  Your Gemini API key", size=14).pack(anchor="w")
        self.label(b, "Get one free at aistudio.google.com → Get API key.\n"
                      "It is saved encrypted on this PC (only your Windows "
                      "user can read it).", size=10, bold=False, fg="#555"
                   ).pack(anchor="w", pady=(2, 8))
        self.e = tk.Entry(b, textvariable=self.k, show="•", width=44,
                          font=(FONT, sz(13)), **FIELD)
        self.e.pack(fill="x", ipady=sz(6))
        r = tk.Frame(b, bg=self.BG)
        r.pack(fill="x", pady=(6, 0))
        soft_button(r, "👁 Show", lambda: self.e.config(
            show="" if self.e.cget("show") else "•"), size=10).pack(
            side="left")

        def paste():
            try:
                self.k.set(self.clipboard_get().strip())
            except Exception:
                pass
        soft_button(r, "📋 Paste", paste, size=10).pack(side="left",
                                                       padx=4)
        soft_button(r, "✔ Check key", self.check, size=10).pack(side="left")
        soft_button(r, "🗑 Remove", lambda: self.k.set(""), size=10).pack(
            side="right")
        self.info = self.label(b, "", size=10, bold=False)
        self.info.pack(anchor="w", pady=(6, 0))
        self.footer()

    def check(self):
        self.info.config(text="⏳ checking…", fg="#555")
        self.update()
        try:
            n = len(gemini_models(self.k.get().strip()))
            self.info.config(text=f"✔ Key works ({n} models)", fg="#059669")
        except Exception as e:
            self.info.config(text=f"✖ {e}", fg=RED)

    def ok(self):
        self.result = self.k.get().strip()
        self.destroy()


class VarEditDialog(Dialog):
    def __init__(self, parent, name="", value="", glob=False, title="Variable"):
        super().__init__(parent, title)
        b = self.body
        self.nm = tk.StringVar(value=name)
        self.val = tk.StringVar(value=value)
        self.scope = tk.StringVar(value="All projects (global)" if glob
                                  else "This project")
        self.label(b, "Name (letters, numbers, _ - no spaces):").pack(
            anchor="w")
        e = tk.Entry(b, textvariable=self.nm, font=(FONT, sz(14)), **FIELD)
        e.pack(fill="x", ipady=sz(5), pady=(2, 8))
        self.label(b, "Value:").pack(anchor="w")
        tk.Entry(b, textvariable=self.val, font=(FONT, sz(14)), **FIELD
                 ).pack(fill="x", ipady=sz(5), pady=(2, 2))
        self.label(b, "A number (5), text (finastrahub.co), or a LIST for "
                      "\u201crepeat for each\u201d:\n   0-10    or    "
                      "a.com, b.com, c.com", size=10, bold=False,
                   fg="#555").pack(anchor="w", pady=(0, 8))
        self.label(b, "Where:").pack(anchor="w")
        Choice(b, self.scope, ["This project", "All projects (global)"],
               cols=2, size=11).pack(fill="x", pady=(2, 6))
        self.err = self.label(b, "", size=10, bold=False, fg=RED)
        self.err.pack(anchor="w")
        self.footer()
        e.focus_set()

    def ok(self):
        n = self.nm.get().strip()
        if not VAR_RE.match(n):
            self.err.config(text="✖ Name: start with a letter, then letters, "
                                 "numbers or _  (example: user, domain_1)")
            return
        self.result = (n, self.val.get(), self.scope.get() != "This project")
        self.destroy()


class VarsDialog(Dialog):
    """Your own variables (tags): {name} anywhere in steps."""

    def __init__(self, app):
        super().__init__(app.root, "Variables")
        self.app = app
        self.g = dict(app.gvars)
        self.p = dict(app.pvars)
        b = self.body
        self.label(b, "🏷  Your variables", size=15).pack(anchor="w")
        self.label(b, "Write {name} in a link, paste text, Find / Count / "
                      "Read word…  and it is replaced by the value.\n"
                      "Numbers also work in Repeat formulas, e.g. n*2.  "
                      "A list (0-10 or a, b, c) can drive a Group: "
                      "\u201crepeat for each\u201d.", size=10, bold=False,
                   fg="#555").pack(anchor="w", fill="x")
        self.tvs = {}
        for key, title, col in (("p", f"📁 This project: {app.project}",
                                 "#eef2ff"),
                                ("g", "🌐 All projects (global)", "#ecfdf5")):
            box = tk.Frame(b, bg=col, padx=sz(10), pady=sz(8))
            box.pack(fill="x", pady=(10, 0))
            self.label(box, title, size=12).pack(anchor="w")
            tv = ttk.Treeview(box, columns=("name", "value"), show="headings",
                              height=4, selectmode="browse")
            tv.heading("name", text="Name")
            tv.heading("value", text="Value")
            tv.column("name", width=sz(150), anchor="w")
            tv.column("value", width=sz(330), anchor="w")
            tv.pack(fill="x", pady=4)
            tv.bind("<Double-1>", lambda e, k=key: self.edit(k))
            self.tvs[key] = tv
            r = tk.Frame(box, bg=col)
            r.pack(fill="x")
            for i, (t, cmd) in enumerate((("➕ Add", lambda k=key: self.add(k)),
                                          ("✏ Edit", lambda k=key: self.edit(k)),
                                          ("🗑 Delete",
                                           lambda k=key: self.delete(k)))):
                soft_button(r, t, cmd, size=10).grid(row=0, column=i,
                                                     sticky="ew", padx=2)
                r.columnconfigure(i, weight=1, uniform="v")
        self.label(b, "Same name in both: this project's value wins.",
                   size=10, bold=False, fg="#666").pack(anchor="w",
                                                         pady=(6, 0))
        self.refresh()
        self.footer()

    def _d(self, key):
        return self.p if key == "p" else self.g

    def refresh(self):
        for key, tv in self.tvs.items():
            tv.delete(*tv.get_children())
            for k, (n, v) in enumerate(sorted(self._d(key).items(),
                                              key=lambda x: x[0].lower())):
                vals = var_values(v)
                show = v if len(vals) < 2 else f"{v}    ({len(vals)} values)"
                tv.insert("", "end", iid=n, values=(n, show),
                          tags=("odd" if k % 2 else "even",))
            tv.tag_configure("odd", background="#f6f7ff")

    def _store(self, n, v, glob, old=None, old_key=None):
        if old is not None:
            self._d(old_key).pop(old, None)
        (self.g if glob else self.p)[n] = v
        self.refresh()

    def add(self, key):
        r = VarEditDialog(self, glob=(key == "g"), title="New variable").run()
        if r:
            self._store(*r)

    def edit(self, key):
        sel = self.tvs[key].selection()
        if not sel:
            return
        n = sel[0]
        r = VarEditDialog(self, n, self._d(key)[n], key == "g").run()
        if r:
            self._store(*r, old=n, old_key=key)

    def delete(self, key):
        sel = self.tvs[key].selection()
        if sel:
            self._d(key).pop(sel[0], None)
            self.refresh()

    def ok(self):
        self.result = (self.g, self.p)
        self.destroy()

class AccountDialog(Dialog):
    """One account for a Group's "run for each account" list."""

    def __init__(self, parent, acc=None):
        super().__init__(parent, "Account")
        acc = acc or {}
        b = self.body
        self.label(b, "Links in the group open with this account.",
                   size=11, bold=False, fg="#555").pack(anchor="w")
        self.browser_rows(b, acc).pack(fill="x")
        self.gm = tk.StringVar(value=str(acc.get("gmail", "")))
        self.label(b, "Gmail account (for Gmail links):").pack(
            anchor="w", pady=(10, 0))
        Choice(b, self.gm, ["", "0", "1", "2", "3", "4", "5", "6", "7"],
               cols=9, size=11,
               labels=["keep", "u/0", "u/1", "u/2", "u/3", "u/4", "u/5",
                       "u/6", "u/7"]).pack(fill="x", pady=(2, 2))
        er = tk.Frame(b, bg=self.BG)
        er.pack(fill="x", pady=(2, 0))
        self.label(er, "or number / email:  ", bold=False).pack(side="left")
        tk.Entry(er, textvariable=self.gm, font=(FONT, sz(13)),
                 **FIELD).pack(side="left", fill="x",
                                            expand=True, ipady=sz(4))
        self.label(b, "keep = use the account written in the link",
                   size=10, bold=False, fg="#666").pack(anchor="w")
        self.footer()

    def ok(self):
        a = dict(self.browser_opts())
        a.pop("new_window", None)
        a.pop("private", None)
        a["gmail"] = self.gm.get().strip().replace("u/", "")
        self.result = a
        self.destroy()


class GmailDialog(Dialog):
    @staticmethod
    def _list_names():
        return sorted(k for k, v in APP_VARS.items()
                      if re.search(r"[\n,;|]", str(v)))

    def _use_list(self):
        n = self._lists.get()
        if not n:
            return
        self.text.delete("1.0", "end")
        self.text.insert("1.0", "{" + n + "}")
        self.update_preview()

    def _save_list(self):
        from tkinter import simpledialog
        words = [w.strip() for w in self.text.get("1.0", "end").splitlines()
                 if w.strip()]
        if len(words) < 2:
            messagebox.showinfo("📋", "Type 2 or more words or domains "
                                "first (one per line).", parent=self)
            return
        n = simpledialog.askstring("📋 Save as a list", "Name of the list "
                                   "(like domains):", parent=self)
        if not n or not VAR_RE.match(n.strip()):
            return
        n = n.strip()
        allp = messagebox.askyesno("📋 " + n, "Use this list in ALL "
                                   "projects?\n\nYes = all projects · "
                                   "No = only this project", parent=self)
        app = getattr(App, "inst", None)
        if app is None:
            return
        val = ", ".join(words)
        (app.gvars if allp else app.pvars)[n] = val
        APP_VARS[n] = val
        app._save_settings()
        self._lists.config(values=self._list_names())
        self._lists.set(n)
        self._use_list()


    """Build a Gmail search link: words / domains, account, folder."""

    def __init__(self, parent, url=""):
        super().__init__(parent, "Gmail search")
        old = parse_gmail_url(url) or {"account": "0", "folder": "Spam",
                                       "words": [], "any": True,
                                       "sender": False, "days": 0,
                                       "cat": "Any tab", "flags": []}
        self.cat = tk.StringVar(value=old.get("cat", "Any tab"))
        self.flags = {f: tk.BooleanVar(value=f in old.get("flags", []))
                      for f in GMAIL_FLAGS}
        acc = str(old["account"])
        self.acc = tk.StringVar(value=f"u/{acc}" if acc.isdigit()
                                and int(acc) <= 4 else "Email / {var}")
        self.email = tk.StringVar(value=acc if ("@" in acc or "{" in acc
                                                or (acc.isdigit() and
                                                    int(acc) > 4)) else "")
        self.folder = tk.StringVar(value=old["folder"])
        self.match = tk.StringVar(value="Any of them (OR)" if old["any"]
                                  else "All of them (AND)")
        self.where = tk.StringVar(value="Sender only (from:)"
                                  if old["sender"] else "Anywhere in mail")
        self.days = tk.StringVar(value=str(old["days"]))
        b = self.body
        self.label(b, "Gmail account:").pack(anchor="w")
        Choice(b, self.acc, ["u/0", "u/1", "u/2", "u/3", "u/4",
                             "Email / {var}"],
               cols=6, size=11).pack(fill="x", pady=(2, 2))
        self.erow = tk.Frame(b, bg=self.BG)
        self.label(self.erow, "Email, number or {user}:  ").pack(side="left")
        ee = tk.Entry(self.erow, textvariable=self.email,
                      font=(FONT, sz(13)), **FIELD)
        ee.pack(side="left", fill="x", expand=True, ipady=sz(5))
        soft_button(self.erow, "⌨", lambda: (ee.focus_set(),
                                             open_touch_keyboard()),
                    size=12, padx=10, pady=3).pack(side="left", padx=(6, 0))
        self.ehint = tk.Label(b, text="u/0 = first account signed in, u/1 = "
                              "second …   Email = always the same account.  "
                              "{user} = from your variable.",
                              bg=self.BG, fg="#666", font=(FONT, sz(10)))
        self.ehint.pack(anchor="w", pady=(0, 8))
        self.label(b, "Look in folder:").pack(anchor="w")
        Choice(b, self.folder, list(GMAIL_FOLDERS), cols=3, size=11
               ).pack(fill="x", pady=(2, 8))
        self.label(b, "Tab (category):").pack(anchor="w")
        Choice(b, self.cat, list(GMAIL_CATS), cols=3, size=11
               ).pack(fill="x", pady=(2, 8))
        self.label(b, "Only mail that is:  (tap to turn on / off)").pack(
            anchor="w")
        fl = tk.Frame(b, bg=self.BG)
        fl.pack(fill="x", pady=(2, 8))
        self._flag_btns = {}
        for k_, f in enumerate(GMAIL_FLAGS):
            bt = tk.Button(fl, text=f, bd=0, relief="flat", cursor="hand2",
                           font=(FONT, sz(11), "bold"), pady=sz(7),
                           command=lambda f=f: self._flip(f))
            bt.grid(row=k_ // 3, column=k_ % 3, sticky="ew", padx=2, pady=2)
            fl.columnconfigure(k_ % 3, weight=1, uniform="f")
            self._flag_btns[f] = bt
        self._paint_flags()
        self.label(b, "Words or domains (one per line):").pack(anchor="w")
        tf = tk.Frame(b, bg=self.BG)
        tf.pack(fill="x", pady=(2, 2))
        self.text = tk.Text(tf, height=5, width=36, font=(FONT, sz(13)),
                            **FIELD, wrap="word")
        self.text.pack(side="left", fill="x", expand=True)
        self.text.insert("1.0", "\n".join(old["words"]))
        side = tk.Frame(tf, bg=self.BG)
        side.pack(side="left", fill="y", padx=(6, 0))
        soft_button(side, "⌨", lambda: (self.text.focus_set(),
                                        open_touch_keyboard()),
                    size=12, padx=10, pady=3).pack(fill="x")
        lr = tk.Frame(b, bg=self.BG)          # 📋 saved lists (variables)
        lr.pack(fill="x", pady=(0, 6))
        self.label(lr, "📋 Saved list:", size=11).pack(side="left")
        self._lists = ttk.Combobox(lr, width=16, state="readonly",
                                   values=self._list_names())
        self._lists.pack(side="left", padx=4)
        soft_button(lr, "＋ Use", self._use_list, size=10, padx=8,
                    pady=2).pack(side="left")
        soft_button(lr, "💾 Save these as a list…", self._save_list,
                    size=10, padx=8, pady=2).pack(side="left", padx=4)

        def paste():
            try:
                self.text.insert("insert", self.clipboard_get())
            except Exception:
                pass
            self.update_preview()

        soft_button(side, "📋", paste, size=12, padx=10, pady=3
                    ).pack(fill="x", pady=4)
        soft_button(side, "✖", lambda: (self.text.delete("1.0", "end"),
                                        self.update_preview()),
                    size=12, padx=10, pady=3).pack(fill="x")
        tk.Label(b, text='Example:  finastrahub.co   or   "free offer"',
                 bg=self.BG, fg="#666", font=(FONT, sz(10))
                 ).pack(anchor="w", pady=(0, 8))
        self.label(b, "Find mail that has:").pack(anchor="w")
        Choice(b, self.match, ["Any of them (OR)", "All of them (AND)"],
               cols=2, size=11).pack(fill="x", pady=(2, 6))
        self.label(b, "Search in:").pack(anchor="w")
        Choice(b, self.where, ["Anywhere in mail", "Sender only (from:)"],
               cols=2, size=11).pack(fill="x", pady=(2, 6))
        dr = tk.Frame(b, bg=self.BG)
        dr.pack(anchor="w", pady=(2, 8))
        self.label(dr, "Only mail from last  ").pack(side="left")
        NumField(dr, self.days, step=1, width=4).pack(side="left")
        tk.Label(dr, text="  days  (0 = any time)", bg=self.BG,
                 font=(FONT, sz(11))).pack(side="left")
        self.label(b, "Gmail search:").pack(anchor="w")
        self.qlab = tk.Label(b, text="", bg="#fff8e1", fg="#333", anchor="w",
                             justify="left", font=("Consolas", sz(12)),
                             padx=8, pady=6, wraplength=sz(560))
        self.qlab.pack(fill="x", pady=(2, 4))
        self.ulab = tk.Label(b, text="", bg=self.BG, fg="#06c", anchor="w",
                             justify="left", font=(FONT, sz(9)),
                             wraplength=sz(560))
        self.ulab.pack(fill="x")
        soft_button(b, "▶ Test open now", lambda: open_link(
            self.build()[1], parent.browser_opts()
            if hasattr(parent, "browser_opts") else {})
                    ).pack(anchor="w", pady=(6, 0))
        for v in (self.acc, self.email, self.folder, self.match, self.where,
                  self.days, self.cat):
            v.trace_add("write", lambda *a: self.update_preview())
        self.text.bind("<KeyRelease>", lambda e: self.update_preview())
        self.update_preview()
        self.footer()

    def _paint_flags(self):
        for f, bt in self._flag_btns.items():
            on = self.flags[f].get()
            bt.config(text=("✔ " if on else "") + f,
                      bg=BLUE if on else "#e9edfb",
                      fg="white" if on else "#3730a3",
                      activebackground=BLUE if on else "#dbe2fb")

    def _flip(self, f):
        self.flags[f].set(not self.flags[f].get())
        if f in ("Unread", "Read") and self.flags[f].get():
            other = "Read" if f == "Unread" else "Unread"
            self.flags[other].set(False)
        self._paint_flags()
        self.update_preview()

    def build(self):
        words = _gmail_words(self.text.get("1.0", "end"))
        try:
            days = max(0, int(float(self.days.get() or 0)))
        except ValueError:
            days = 0
        q = gmail_query(words, self.folder.get(),
                        self.match.get().startswith("Any"),
                        self.where.get().startswith("Sender"), days,
                        self.cat.get(),
                        [f for f in GMAIL_FLAGS if self.flags[f].get()])
        acc = (self.email.get().strip() if self.acc.get().startswith("Email")
               else self.acc.get()[2:])
        return q, gmail_url(q, acc or "0")

    def update_preview(self):
        if self.acc.get().startswith("Email"):
            self.erow.pack(fill="x", pady=(2, 2), before=self.ehint)
        else:
            self.erow.pack_forget()
        q, u = self.build()
        self.qlab.config(text=q or "(nothing yet: type some words)")
        self.ulab.config(text=u)

    def ok(self):
        self.result = self.build()[1]
        self.destroy()

class ChoicePicker(Dialog):
    """Tap one of a list of names."""

    def __init__(self, parent, title, text, names, current=""):
        super().__init__(parent, title)
        self.var = tk.StringVar(value=current if current in names
                                else names[0])
        self.label(self.body, text).pack(anchor="w")
        Choice(self.body, self.var, names, cols=1, size=12
               ).pack(fill="x", pady=4)
        self.footer()

    def ok(self):
        self.result = self.var.get()
        self.destroy()


class SeqPicker(Dialog):
    """Tap one sequence name."""

    def __init__(self, parent, names, current=""):
        super().__init__(parent, "Choose sequence")
        self.var = tk.StringVar(value=current if current in names
                                else (names[0] if names else ""))
        self.label(self.body, "Tap a sequence:").pack(anchor="w")
        if names:
            Choice(self.body, self.var, names, cols=2, size=12
                   ).pack(fill="x", pady=4)
        else:
            self.label(self.body, "(no other sequences yet - make one in "
                                  "My sequences)", bold=False).pack()
        self.footer()

    def ok(self):
        self.result = self.var.get()
        self.destroy()


def seq_chooser(master, var, names, dialog_parent):
    """Button showing the chosen sequence; tap to choose another."""
    b = soft_button(master, "", None, size=12)

    def draw(*a):
        b.config(text=f"📂  {var.get() or '(choose)'}   ▾")

    def pick():
        lst = names() if callable(names) else list(names)
        r = SeqPicker(dialog_parent, lst, var.get()).run()
        if r:
            var.set(r)

    b.config(command=pick)
    var.trace_add("write", draw)
    draw()
    return b


class StepDialog(Dialog):
    """Add / edit one sequence step."""

    def __init__(self, parent, step, seq_names=()):
        super().__init__(parent, "Step")
        s = dict(step)
        self.seq_names = list(seq_names)
        self.type = tk.StringVar(value={"click": "🖱 Click", "key": "⌨ Key",
                                        "link": "🔗 Link", "wait": "⏱ Wait",
                                        "read": "🔍 Read",
                                        "paste": "📋 Paste",
                                        "group": "🗂 Group",
                                        "find": "🎯 Find",
                                        "count": "🔢 Count",
                                        "set": "🧮 Set var",
                                        "if": "🔀 If var",
                                        "ai": "🤖 AI reply"}[s.get(
                                            "type", "click")])
        self.c_by = tk.StringVar(value="Reading the number" if s.get("by") == "read"
                                 else "Counting a word")
        self.c_name = tk.StringVar(value=s.get("save_as") or "count")
        self.c_use = tk.StringVar(value={"step": "Run a step N times",
                                         "seq": "Run a sequence N times"}.get(
            s.get("use"), "Just save it"))
        self.c_step = tk.StringVar(value=str(s.get("use_step", 1)))
        first_seq = self.seq_names[0] if self.seq_names else ""
        self.c_seq = tk.StringVar(value=s.get("use_seq", first_seq))
        self.c_formula = tk.StringVar(value=s.get("use_n", ""))
        self.c_op = tk.StringVar(value=s.get("op", "any"))
        self.c_num = tk.StringVar(value=fmt(s.get("num", 0)))
        self.c_test = tk.StringVar(value="")
        self.f_kw = tk.StringVar(value=s.get("keyword", ""))
        self.f_not = tk.StringVar(value=s.get("not_kw", ""))
        self.f_look = tk.StringVar(value="🖼 Picture" if s.get("look") ==
                                   "picture" else "🔤 Words")
        self.f_img = s.get("img", "")
        self.f_imgwh = (s.get("img_w"), s.get("img_h"))
        self.f_conf = tk.StringVar(value=fmt(fnum(s.get("conf", 85), 85)))
        self.f_scales = tk.BooleanVar(value=bool(s.get("scales")))
        self.f_mode = tk.StringVar(value={"equals": "Equals",
                                          "regex": "Regex"}.get(
            s.get("fmode"), "Contains"))
        self.f_whole = tk.BooleanVar(value=s.get("whole", True))
        self.f_which = tk.StringVar(value={
            "last": "Last", "number": "Number", "nearest": "Nearest to spot",
            "next to word": "Next to word",
            "random": "Random (new each time)"}.get(s.get("which"), "First"))
        self.f_n = tk.StringVar(value=str(s.get("n", 1)))
        self.f_chance = tk.StringVar(value=fmt(s.get("chance", 100)))
        self.nx = tk.StringVar(value=str(s.get("nx", 0)))
        self.ny = tk.StringVar(value=str(s.get("ny", 0)))
        self.f_near = tk.StringVar(value=s.get("near", ""))
        self.f_dx = tk.StringVar(value=str(s.get("dx", 0)))
        self.f_dy = tk.StringVar(value=str(s.get("dy", 0)))
        self.f_test = tk.StringVar(value="")
        self.yes_title = tk.StringVar(value="✔ If it matches:")
        self.no_title = tk.StringVar(value="✖ If not:")
        self.g_steps = json.loads(json.dumps(s.get("steps", [])))
        self.p_click = tk.BooleanVar(value=s.get("click_first", True))
        self.cx = tk.StringVar(value=str(s.get("cx", 0)))
        self.cy = tk.StringVar(value=str(s.get("cy", 0)))
        self.p_source = tk.StringVar(
            value="Pick by reading screen" if s.get("source") == "ocr"
            else "Same text every time")
        self.p_text0 = s.get("text", "")
        self.p_mode = tk.StringVar(value={"equals": "Equals",
                                          "regex": "Regex"}.get(
            s.get("pmode"), "Contains"))
        self.p_pairs0 = [dict(pr) for pr in s.get("pairs", [])]
        self.p_nomatch = tk.StringVar(value={"skip": "Skip",
                                             "stop": "Stop"}.get(
            s.get("nomatch"), "Paste default"))
        self.p_default = tk.StringVar(value=s.get("default", ""))
        self.p_enter = tk.BooleanVar(value=s.get("enter", False))
        self.p_how = tk.StringVar(value="Type letters"
                                  if s.get("how") == "type"
                                  else "Paste (Ctrl+V)")
        self.aw = tk.StringVar(value=fmt(s.get("aw", 300)))
        self.ah = tk.StringVar(value=fmt(s.get("ah", 60)))
        self.method = tk.StringVar(value={"uia": "Windows text",
                                          "ocr": "OCR (picture)"}.get(
            s.get("method"), "Auto"))
        self.allw_txt = tk.StringVar(value="All of the words" if s.get("allw")
                                     else "Any of the words")
        self.mmode = tk.StringVar(value={"equals": "Equals", "regex": "Regex",
                                         "number": "Number"}.get(
            s.get("mmode"), "Contains"))
        self.pattern = tk.StringVar(value=s.get("pattern", ""))
        self.op = tk.StringVar(value=s.get("op", "≥"))
        self.num = tk.StringVar(value=fmt(s.get("num", 0)))
        self.timeout = tk.StringVar(value=fmt(s.get("timeout", 0)))
        self.on_yes = tk.StringVar(value=s.get("on_yes", "Continue"))
        self.yes_step = tk.StringVar(value=str(s.get("yes_step", 1)))
        self.on_no = tk.StringVar(value=s.get("on_no", "Stop"))
        self.no_step = tk.StringVar(value=str(s.get("no_step", 1)))
        _ops = {"+": "➕ Add", "-": "➖ Subtract", "=": "= Set to",
                "formula": "🧮 Formula"}
        self.br_set = {}
        for side in ("yes", "no"):
            sp = s.get(f"{side}_set") or {}
            self.br_set[side] = (
                tk.StringVar(value=_ops.get(sp.get("op"), "No change")
                             if sp.get("var") else "No change"),
                tk.StringVar(value=sp.get("var", "")),
                tk.StringVar(value=str(sp.get("value", "1"))))
        first = self.seq_names[0] if self.seq_names else ""
        self.yes_seq = tk.StringVar(value=s.get("yes_seq", first))
        self.no_seq = tk.StringVar(value=s.get("no_seq", first))
        self.yes_proj = tk.StringVar(value=s.get("yes_project", ""))
        self.no_proj = tk.StringVar(value=s.get("no_project", ""))
        self.read_result = tk.StringVar(value="")
        self.x = tk.StringVar(value=str(s.get("x", 0)))
        self.y = tk.StringVar(value=str(s.get("y", 0)))
        self.btn = tk.StringVar(value=s.get("button", "Left"))
        self.key = tk.StringVar(value=s.get("key", "Right Arrow (next)"))
        self.times = tk.StringVar(value=s.get("times_expr")
                                  or fmt(s.get("times", 1)))
        self.save_as = tk.StringVar(value=s.get("save_as", ""))
        self.tmin = tk.StringVar(value=fmt(s.get("tmin", 0.5)))
        self.tmax = tk.StringVar(value=fmt(s.get("tmax", 1)))
        self.url = tk.StringVar(value=s.get("url", ""))
        self.amin = tk.StringVar(value=fmt(s.get("amin", 0)))
        self.amax = tk.StringVar(value=fmt(s.get("amax", 2)))
        self.name = tk.StringVar(value=s.get("name", ""))
        self.run_mode = tk.StringVar(
            value="Only once (first loop)" if s.get("run") == "once"
            else "Every loop")

        b = self.body
        nr = tk.Frame(b, bg=self.BG)
        nr.pack(fill="x", pady=(0, 8))
        self.label(nr, "Name:  ").pack(side="left")
        ne = tk.Entry(nr, textvariable=self.name, font=(FONT, sz(14)),
                      **FIELD)
        ne.pack(side="left", fill="x", expand=True, ipady=sz(6))
        soft_button(nr, "⌨", lambda: (ne.focus_set(), open_touch_keyboard()),
                    size=13, padx=12, pady=4).pack(side="left", padx=(6, 0))
        rr = tk.Frame(b, bg=self.BG)
        rr.pack(fill="x", pady=(0, 8))
        self.label(rr, "Runs:   ").pack(side="left")
        Choice(rr, self.run_mode, ["Every loop", "Only once (first loop)"],
               cols=2).pack(side="left", fill="x", expand=True)
        self.label(b, "What should this step do?").pack(anchor="w")
        Choice(b, self.type, ["🖱 Click", "⌨ Key", "🔗 Link", "⏱ Wait",
                              "🔍 Read", "📋 Paste", "🗂 Group", "🎯 Find",
                              "🔢 Count", "🧮 Set var", "🔀 If var",
                              "🤖 AI reply"],
               cols=4, size=11).pack(fill="x", pady=(4, 10))

        self.area = tk.Frame(b, bg=self.BG)
        self.area.pack(fill="both", expand=True)

        # --- click panel
        cp = self.click_panel = tk.Frame(self.area, bg=self.BG)
        big_button(cp, "📍  Pick the spot on screen",
                   lambda: self.pick_into(self.x, self.y), size=14,
                   pady=12).pack(fill="x")
        xy = tk.Frame(cp, bg=self.BG)
        xy.pack(anchor="w", pady=8)
        self.label(xy, "X ").pack(side="left")
        NumField(xy, self.x, step=1, maxv=99999).pack(side="left")
        self.label(xy, "   Y ").pack(side="left")
        NumField(xy, self.y, step=1, maxv=99999).pack(side="left")
        self.label(cp, "Click type:").pack(anchor="w")
        Choice(cp, self.btn, CLICK_TYPES, cols=3).pack(fill="x",
                                                       pady=(2, 8))

        # --- key panel
        kp = self.key_panel = tk.Frame(self.area, bg=self.BG)
        self.label(kp, "Key:").pack(anchor="w")
        Choice(kp, self.key, list(KEYS), cols=4, size=11).pack(fill="x",
                                                                pady=(2, 8))
        self.key_any = tk.StringVar(value="" if self.key.get() in KEYS
                                    else self.key.get())
        ab_ = tk.Frame(kp, bg="#eef2ff", padx=sz(8), pady=sz(6))
        ab_.pack(fill="x", pady=(0, 8))
        self.label(ab_, "…or ANY key / combo (type it):").pack(anchor="w")
        ar_ = tk.Frame(ab_, bg=ab_["bg"])
        ar_.pack(fill="x", pady=(2, 2))
        ae_ = tk.Entry(ar_, textvariable=self.key_any, font=(FONT, sz(15)),
                       **FIELD)
        ae_.pack(side="left", fill="x", expand=True, ipady=sz(5))
        soft_button(ar_, "⌨", lambda: (ae_.focus_set(), open_touch_keyboard()),
                    size=12, padx=10, pady=3).pack(side="left", padx=(6, 0))
        soft_button(ar_, "✖", lambda: self.key_any.set(""), size=12, padx=10,
                    pady=3).pack(side="left", padx=(4, 0))
        qr_ = tk.Frame(ab_, bg=ab_["bg"])
        qr_.pack(fill="x", pady=(2, 0))
        for t_ in ("j", "k", "e", "shift+j", "ctrl+enter", "F5", "#"):
            soft_button(qr_, t_, lambda v=t_: self.key_any.set(v), size=10,
                        padx=6, pady=2).pack(side="left", padx=(0, 4))
        self.key_info = self.label(ab_, "", size=10, bold=False)
        self.key_info.pack(anchor="w", pady=(2, 0))
        self.label(ab_, "Examples: j · shift+j · ctrl+enter · alt+left · F5 · "
                        "ctrl+shift+t · esc · space", size=10, bold=False,
                   fg="#666").pack(anchor="w")

        def _ka(*a):
            t_ = self.key_any.get().strip()
            if not t_:
                self.key_info.config(text="(empty = use the key chosen above)",
                                     fg="#666")
                return
            try:
                parse_keys(t_)
                self.key_info.config(text=f"✔ will press:  {t_}",
                                     fg="#059669")
            except ValueError as e:
                self.key_info.config(text=f"✖ {e}", fg=RED)
        self.key_any.trace_add("write", _ka)
        self.key.trace_add("write", lambda *a: self.key_any.set("")
                           if self.key.get() in KEYS else None)
        _ka()

        # --- repeat (click + key)
        rp = self.repeat_panel = tk.Frame(self.area, bg=self.BG)
        r1 = tk.Frame(rp, bg=self.BG)
        r1.pack(anchor="w")
        self.label(r1, "How many times:  ").pack(side="left")
        NumField(r1, self.times, step=1, minv=1, width=10).pack(side="left")
        self.label(rp, "A number, or a formula with a saved number: n · n/10 "
                       "(rounds down) · n-5 · min(n, 50) · ceil(n/10)",
                   size=10, bold=False, fg="#666").pack(anchor="w")
        self.wait_row(rp, self.tmin, self.tmax,
                      "Gap between those times (sec):").pack(anchor="w",
                                                             pady=(8, 0))

        # --- link panel
        lp = self.link_panel = tk.Frame(self.area, bg=self.BG)
        self.url_row(lp, self.url).pack(fill="x")
        self.browser_rows(lp, s).pack(fill="x")

        # --- read panel
        rd = self.read_panel = tk.Frame(self.area, bg=self.BG)
        self.box_buttons(rd).pack(fill="x")
        soft_button(rd, "📍 or pick just a point (centre)",
                    lambda: self.pick_into(self.x, self.y), size=11
                    ).pack(anchor="w", pady=(4, 0))
        xy2 = tk.Frame(rd, bg=self.BG)
        xy2.pack(anchor="w", pady=6)
        self.label(xy2, "X ").pack(side="left")
        NumField(xy2, self.x, step=1, maxv=99999).pack(side="left")
        self.label(xy2, "   Y ").pack(side="left")
        NumField(xy2, self.y, step=1, maxv=99999).pack(side="left")
        ar = tk.Frame(rd, bg=self.BG)
        ar.pack(anchor="w", pady=(0, 6))
        self.label(ar, "Area (for OCR)  W ").pack(side="left")
        NumField(ar, self.aw, step=20, minv=20, maxv=2000).pack(side="left")
        self.label(ar, "  H ").pack(side="left")
        NumField(ar, self.ah, step=10, minv=10, maxv=1200).pack(side="left")
        self.label(rd, "Read with:").pack(anchor="w")
        Choice(rd, self.method, ["Auto", "Windows text", "OCR (picture)"],
               cols=3).pack(fill="x", pady=(2, 6))
        tr = tk.Frame(rd, bg=self.BG)
        tr.pack(fill="x", pady=(0, 8))
        soft_button(tr, "🔍 Test read now", self.test_read
                    ).pack(side="left")
        tk.Label(tr, textvariable=self.read_result, bg=self.BG, fg="#0d47a1",
                 font=(FONT, sz(11)), wraplength=sz(330), justify="left",
                 anchor="w").pack(side="left", padx=8, fill="x", expand=True)

        self.label(rd, "Text must:").pack(anchor="w")
        Choice(rd, self.mmode, ["Contains", "Equals", "Regex", "Number"],
               cols=4).pack(fill="x", pady=(2, 4))
        self.pat_row = tk.Frame(rd, bg=self.BG)
        pe = tk.Entry(self.pat_row, textvariable=self.pattern,
                      font=(FONT, sz(14)), **FIELD)
        pe.pack(side="left", fill="x", expand=True, ipady=sz(6))
        soft_button(self.pat_row, "⌨",
                    lambda: (pe.focus_set(), open_touch_keyboard()),
                    size=13, padx=12, pady=4).pack(side="left", padx=(6, 0))
        soft_button(self.pat_row, "➕ or", lambda e_=pe: (e_.insert("end", " | "),
                                                        e_.icursor("end"),
                                                        e_.focus_set()),
                    size=11, padx=8, pady=4).pack(side="left", padx=(6, 0))
        self.allw_row = Choice(rd, self.allw_txt, ["Any of the words",
                                                   "All of the words"],
                               cols=2, size=10)
        self.num_row = tk.Frame(rd, bg=self.BG)
        Choice(self.num_row, self.op, ["=", ">", "<", "≥", "≤"], cols=5
               ).pack(side="left")
        NumField(self.num_row, self.num, step=1, minv=-1e12, maxv=1e12,
                 width=8).pack(side="left", padx=(8, 0))
        self.hint = self.label(rd, "", size=10, bold=False, fg="#666")
        self.after_match = tk.Frame(self.area, bg=self.BG)
        tm = tk.Frame(self.after_match, bg=self.BG)
        tm.pack(anchor="w", pady=(6, 0))
        self.label(tm, "Keep checking for up to ").pack(side="left")
        NumField(tm, self.timeout, step=1, maxv=3600, width=4
                 ).pack(side="left")
        self.label(tm, " sec").pack(side="left")
        for title, var, stepv, seqv in (
                (self.yes_title, self.on_yes, self.yes_step, self.yes_seq),
                (self.no_title, self.on_no, self.no_step, self.no_seq)):
            tl = self.label(self.after_match, "")
            tl.config(textvariable=title)
            tl.pack(anchor="w", pady=(8, 0))
            row = tk.Frame(self.after_match, bg=self.BG)
            row.pack(fill="x")
            Choice(row, var, ACTIONS, cols=3, size=11).pack(fill="x")
            sr = tk.Frame(self.after_match, bg=self.BG)
            self.label(sr, "   step number: ", bold=False).pack(side="left")
            NumField(sr, stepv, step=1, minv=1, maxv=999, width=4
                     ).pack(side="left")
            qr = tk.Frame(self.after_match, bg=self.BG)
            self.label(qr, "   sequence: ", bold=False).pack(side="left")
            seq_chooser(qr, seqv, self.seq_names, self).pack(
                side="left", fill="x", expand=True)
            pvar = self.yes_proj if var is self.on_yes else self.no_proj
            prr = tk.Frame(self.after_match, bg=self.BG)
            self.label(prr, "   project: ", bold=False).pack(side="left")
            pbt = soft_button(prr, "", None, size=11)

            def _pd(*a, b_=pbt, v_=pvar):
                b_.config(text=f"📁  {v_.get() or '(choose)'}   ▾")

            def _pp(v_=pvar):
                names = list_projects()
                if not names:
                    messagebox.showinfo("Project", "No projects yet.",
                                        parent=self)
                    return
                r_ = ChoicePicker(self, "Open project", "Open which project "
                                  "(and START it)?", names, v_.get()).run()
                if r_:
                    v_.set(r_)
            pbt.config(command=_pp)
            pvar.trace_add("write", _pd)
            _pd()
            pbt.pack(side="left", fill="x", expand=True)
            qr._proj_row = prr
            var.trace_add("write", lambda *a, v=var, f=sr, q=qr, r=row:
                          self._show_goto(v, f, q, r))
            self._show_goto(var, sr, qr, row)
            # also change a variable on this answer
            side = "yes" if var is self.on_yes else "no"
            vop, vnm, vval = self.br_set[side]
            vb = tk.Frame(self.after_match, bg="#ecfeff", padx=sz(8),
                          pady=sz(4))
            vb.pack(fill="x", pady=(4, 0))
            self.label(vb, "🧮 and change a variable:", size=11).pack(
                anchor="w")
            Choice(vb, vop, ["No change", "➕ Add", "➖ Subtract",
                             "= Set to", "🧮 Formula"], cols=5, size=10
                   ).pack(fill="x", pady=(2, 2))
            vr = tk.Frame(vb, bg=vb["bg"])
            ne = tk.Entry(vr, textvariable=vnm, width=10,
                          font=(FONT, sz(13)), **FIELD)
            ne.pack(side="left", ipady=sz(4))

            def _pick(v_=vnm):
                names = sorted(set(APP_VARS) | {"count"}, key=str.lower)
                r_ = ChoicePicker(self, "Variable", "Which variable?",
                                  names, v_.get()).run()
                if r_:
                    v_.set(r_)
            soft_button(vr, "🏷▾", _pick, size=11, padx=6, pady=3
                        ).pack(side="left", padx=(4, 8))
            vl = self.label(vr, "", bold=False)
            vl.pack(side="left")
            tk.Entry(vr, textvariable=vval, width=10, font=(FONT, sz(13)),
                     **FIELD).pack(side="left", fill="x", expand=True,
                                   ipady=sz(4))

            def _vs(*a, op_=vop, row_=vr, l_=vl, n_=vnm, v_=vval):
                o = op_.get()
                if o == "No change":
                    row_.pack_forget()
                else:
                    row_.pack(fill="x", pady=(2, 2))
                l_.config(text={"➕ Add": "+ ", "➖ Subtract": "- ",
                                "= Set to": "= ", "🧮 Formula": "= "}.get(
                    o, ""))
            vop.trace_add("write", _vs)
            _vs()
        self.mmode.trace_add("write", lambda *a: self._show_match())
        self._show_match()

        # --- find & click panel
        fp = self.find_panel = tk.Frame(self.area, bg=self.BG)
        self.label(fp, "Look for:").pack(anchor="w")
        Choice(fp, self.f_look, ["🔤 Words", "🖼 Picture"], cols=2,
               size=11).pack(fill="x", pady=(2, 6))
        fw = self.f_words = tk.Frame(fp, bg=self.BG)
        fw.pack(fill="x")
        self.label(fw, "Find this word / button:").pack(anchor="w")
        kr = tk.Frame(fw, bg=self.BG)
        kr.pack(fill="x", pady=(2, 4))
        ke = tk.Entry(kr, textvariable=self.f_kw, font=(FONT, sz(14)),
                      **FIELD)
        ke.pack(side="left", fill="x", expand=True, ipady=sz(6))
        soft_button(kr, "⌨", lambda: (ke.focus_set(), open_touch_keyboard()),
                    size=13, padx=12, pady=4).pack(side="left", padx=(6, 0))
        soft_button(kr, "➕ or", lambda e_=ke: (e_.insert("end", " | "),
                                                        e_.icursor("end"),
                                                        e_.focus_set()),
                    size=11, padx=8, pady=4).pack(side="left", padx=(6, 0))
        Choice(fw, self.f_mode, ["Contains", "Equals", "Regex"], cols=3,
               size=11).pack(fill="x", pady=(0, 2))
        self.label(fw, "✖ But not (skip a match whose text has these - "
                       "like Leave site):", size=11).pack(anchor="w",
                                                         pady=(4, 0))
        tk.Entry(fw, textvariable=self.f_not, font=(FONT, sz(13)),
                 **FIELD).pack(fill="x", pady=(2, 4), ipady=sz(4))
        self.label(fw, "Tip: Equals is best for short button words like "
                       "\u201cBack\u201d.  Several words: put | between "
                       "them (Accept | OK | Yes) - any of them is found.",
                   size=10, bold=False, fg="#666").pack(anchor="w")
        # 🖼 picture
        fq = self.f_pic = tk.Frame(fp, bg=self.BG)
        self.label(fq, "The picture to find:").pack(anchor="w")
        pr_ = tk.Frame(fq, bg=self.BG)
        pr_.pack(fill="x", pady=(2, 4))
        self.f_thumb = tk.Label(pr_, bg="#ffffff", relief="solid", bd=1,
                                text="no picture yet", fg="#888",
                                font=(FONT, sz(10)))
        self.f_thumb.pack(side="left", padx=(0, 8))
        big_button(pr_, "✂  Cut it from the screen", self.cut_picture,
                   bg="#7c3aed", abg="#8b5cf6", size=11, pady=7
                   ).pack(side="left")
        cf_ = tk.Frame(fq, bg=self.BG)
        cf_.pack(anchor="w", pady=(2, 2))
        self.label(cf_, "Match at least  ").pack(side="left")
        NumField(cf_, self.f_conf, step=5, minv=50, maxv=100, width=4
                 ).pack(side="left")
        self.label(cf_, " %   (85 is good)", bold=False).pack(side="left")
        Toggle(fq, "Also find it bigger / smaller (other zoom)",
               self.f_scales).pack(fill="x", pady=(2, 2))
        self.label(fq, "Drag a tight box round the icon / arrow / button - "
                       "only the part that always looks the same.",
                   size=10, bold=False, fg="#666").pack(anchor="w")
        self.f_look.trace_add("write", lambda *a: self._show_look())
        self.f_boxrow = self.box_buttons(
            fp, after=lambda: self.f_whole.set(False))
        self.f_boxrow.pack(fill="x", pady=(8, 4))
        Toggle(fp, "Search the whole screen", self.f_whole
               ).pack(fill="x")
        self.f_area = tk.Frame(fp, bg=self.BG)
        soft_button(self.f_area, "📍 Pick centre of search box",
                    lambda: self.pick_into(self.x, self.y)).pack(anchor="w")
        ar2 = tk.Frame(self.f_area, bg=self.BG)
        ar2.pack(anchor="w", pady=(4, 0))
        self.label(ar2, "X ").pack(side="left")
        NumField(ar2, self.x, step=1, maxv=99999, width=5).pack(side="left")
        self.label(ar2, " Y ").pack(side="left")
        NumField(ar2, self.y, step=1, maxv=99999, width=5).pack(side="left")
        ar3 = tk.Frame(self.f_area, bg=self.BG)
        ar3.pack(anchor="w", pady=(4, 0))
        self.label(ar3, "Box W ").pack(side="left")
        NumField(ar3, self.aw, step=50, minv=20, maxv=8000, width=5
                 ).pack(side="left")
        self.label(ar3, " H ").pack(side="left")
        NumField(ar3, self.ah, step=50, minv=10, maxv=5000, width=5
                 ).pack(side="left")
        self.f_whole.trace_add("write", lambda *a: self._show_find())
        self.f_after_area = tk.Frame(fp, bg=self.BG)
        self.f_after_area.pack(fill="x")
        fa = self.f_after_area
        self.label(fa, "Read with:").pack(anchor="w", pady=(6, 0))
        Choice(fa, self.method, ["Auto", "Windows text", "OCR (picture)"],
               cols=3, size=11).pack(fill="x", pady=(2, 4))
        cr = tk.Frame(fa, bg="#fdf4ff", padx=sz(8), pady=sz(5))
        cr.pack(fill="x", pady=(2, 2))
        self.label(cr, "🎲 Click chance:  ").pack(side="left")
        NumField(cr, self.f_chance, step=5, minv=0, maxv=100, width=4
                 ).pack(side="left")
        self.label(cr, " %", bold=False).pack(side="left")
        for t_ in ("100", "50", "33", "10"):
            soft_button(cr, f"{t_}%", lambda v=t_: self.f_chance.set(v),
                        size=10, padx=6, pady=2).pack(side="left",
                                                      padx=(4, 0))
        self.f_ch_hint = self.label(fa, "", size=10, bold=False, fg="#86198f")
        self.f_ch_hint.pack(anchor="w", pady=(0, 6))

        def _fch(*a):
            c_ = fnum(self.f_chance.get(), 100)
            self.f_ch_hint.config(
                text="   100% = always clicks when found." if c_ >= 100 else
                f"   When found, it clicks about {fmt(c_)}% of the time "
                f"(random). Other times it does not click and just goes "
                f"to the next step.")
        self.f_chance.trace_add("write", _fch)
        _fch()
        self.label(fa, "If it finds more than one, click:").pack(anchor="w")
        Choice(fa, self.f_which, ["First", "Last", "Number",
                                  "Nearest to spot", "Next to word",
                                  "Random (new each time)"],
               cols=3, size=11).pack(fill="x", pady=(2, 2))
        self.f_num_row = tk.Frame(fa, bg=self.BG)
        self.label(self.f_num_row, "   number (from top, left to right): ",
                   bold=False).pack(side="left")
        NumField(self.f_num_row, self.f_n, step=1, minv=1, maxv=99, width=3
                 ).pack(side="left")
        self.f_near_row = tk.Frame(fa, bg=self.BG)
        soft_button(self.f_near_row, "📍 Pick the spot",
                    lambda: self.pick_into(self.nx, self.ny)).pack(side="left")
        self.label(self.f_near_row, "  X ").pack(side="left")
        NumField(self.f_near_row, self.nx, step=1, maxv=99999, width=5
                 ).pack(side="left")
        self.label(self.f_near_row, " Y ").pack(side="left")
        NumField(self.f_near_row, self.ny, step=1, maxv=99999, width=5
                 ).pack(side="left")
        self.f_word_row = tk.Frame(fa, bg=self.BG)
        self.label(self.f_word_row, "   next to: ").pack(side="left")
        tk.Entry(self.f_word_row, textvariable=self.f_near,
                 font=(FONT, sz(13)), **FIELD
                 ).pack(side="left", fill="x", expand=True, ipady=sz(5))
        self.f_which.trace_add("write", lambda *a: self._show_find())
        self.f_click_lbl = self.label(fa, "Click:")
        self.f_click_lbl.pack(anchor="w", pady=(8, 0))
        Choice(fa, self.btn, CLICK_TYPES, cols=3, size=11
               ).pack(fill="x", pady=(2, 2))
        off = tk.Frame(fa, bg=self.BG)
        off.pack(anchor="w", pady=(2, 0))
        self.label(off, "Offset  X ").pack(side="left")
        NumField(off, self.f_dx, step=10, minv=-2000, maxv=2000, width=4
                 ).pack(side="left")
        self.label(off, "  Y ").pack(side="left")
        NumField(off, self.f_dy, step=10, minv=-2000, maxv=2000, width=4
                 ).pack(side="left")
        tf = tk.Frame(fa, bg=self.BG)
        tf.pack(fill="x", pady=(8, 0))
        soft_button(tf, "🔍 Test find (shows boxes)", self.test_find
                    ).pack(side="left")
        tk.Label(fa, textvariable=self.f_test, bg=self.BG, fg="#0d47a1",
                 font=(FONT, sz(11)), wraplength=sz(440), justify="left",
                 anchor="w").pack(fill="x", pady=(4, 0))
        self._show_find()

        # --- count panel
        cp = self.count_panel = tk.Frame(self.area, bg=self.BG)
        self.label(cp, "Get a number from the screen, give it a name, then use "
                       "it.", size=11, bold=False, fg="#555").pack(anchor="w")
        self.label(cp, "Get the number by:").pack(anchor="w", pady=(4, 0))
        Choice(cp, self.c_by, ["Counting a word", "Reading the number"],
               cols=2).pack(fill="x", pady=(2, 4))
        self.c_kw_lbl = self.label(cp, "")
        self.c_kw_lbl.pack(anchor="w")
        ckr = tk.Frame(cp, bg=self.BG)
        ckr.pack(fill="x", pady=(2, 2))
        cke = tk.Entry(ckr, textvariable=self.f_kw, font=(FONT, sz(14)),
                       **FIELD)
        cke.pack(side="left", fill="x", expand=True, ipady=sz(6))
        soft_button(ckr, "⌨", lambda: (cke.focus_set(), open_touch_keyboard()),
                    size=13, padx=12, pady=4).pack(side="left", padx=(6, 0))
        soft_button(ckr, "➕ or", lambda e_=cke: (e_.insert("end", " | "),
                                                        e_.icursor("end"),
                                                        e_.focus_set()),
                    size=11, padx=8, pady=4).pack(side="left", padx=(6, 0))
        self.c_mode_row = Choice(cp, self.f_mode, ["Contains", "Equals",
                                                   "Regex"], cols=3, size=11)
        self.c_mode_row.pack(fill="x", pady=(0, 2))
        self.c_hint = self.label(cp, "", size=10, bold=False, fg="#666")
        self.c_hint.pack(anchor="w")
        self.box_buttons(cp, after=lambda: self.f_whole.set(False)
                         ).pack(fill="x", pady=(8, 4))
        Toggle(cp, "Search the whole screen", self.f_whole).pack(fill="x")
        self.label(cp, "Read with:").pack(anchor="w", pady=(6, 0))
        Choice(cp, self.method, ["Auto", "Windows text", "OCR (picture)"],
               cols=3, size=11).pack(fill="x", pady=(2, 4))
        nr2 = tk.Frame(cp, bg=self.BG)
        nr2.pack(fill="x", pady=(6, 0))
        self.label(nr2, "📥 Save it as: ").pack(side="left")
        tk.Entry(nr2, textvariable=self.c_name, font=(FONT, sz(14)),
                 **FIELD, width=10).pack(side="left", ipady=sz(5))
        self.label(nr2, "  (one word)", size=10, bold=False,
                   fg="#666").pack(side="left")
        ct = tk.Frame(cp, bg=self.BG)
        ct.pack(fill="x", pady=(8, 0))
        soft_button(ct, "🔍 Test count now", self.test_count).pack(side="left")
        tk.Label(cp, textvariable=self.c_test, bg=self.BG, fg="#0d47a1",
                 font=(FONT, sz(12), "bold"), wraplength=sz(440),
                 justify="left", anchor="w").pack(fill="x", pady=(4, 0))

        self.label(cp, "Use it:").pack(anchor="w", pady=(10, 0))
        Choice(cp, self.c_use, ["Just save it", "Run a step N times",
                                "Run a sequence N times"], cols=3, size=11
               ).pack(fill="x", pady=(2, 2))
        self.c_use_box = tk.Frame(cp, bg=self.BG)
        self.c_use_box.pack(fill="x")
        self.c_step_row = tk.Frame(self.c_use_box, bg=self.BG)
        self.label(self.c_step_row, "   step number: ").pack(side="left")
        NumField(self.c_step_row, self.c_step, step=1, minv=1, maxv=999,
                 width=4).pack(side="left")
        self.c_seq_row = tk.Frame(self.c_use_box, bg=self.BG)
        self.label(self.c_seq_row, "   sequence: ").pack(side="left")
        seq_chooser(self.c_seq_row, self.c_seq, self.seq_names, self
                    ).pack(side="left", fill="x", expand=True)
        self.c_n_row = tk.Frame(self.c_use_box, bg=self.BG)
        self.label(self.c_n_row, "   N = ").pack(side="left")
        tk.Entry(self.c_n_row, textvariable=self.c_formula,
                 font=(FONT, sz(14)), **FIELD, width=14
                 ).pack(side="left", ipady=sz(5))
        self.c_n_hint = self.label(self.c_use_box, "", size=10, bold=False,
                                   fg="#666")

        self.label(cp, "Check (decides what happens next):").pack(
            anchor="w", pady=(10, 0))
        chk = tk.Frame(cp, bg=self.BG)
        chk.pack(fill="x", pady=(2, 0))
        Choice(chk, self.c_op, ["any", "=", ">", "<", "≥", "≤"], cols=6,
               size=11).pack(side="left", fill="x", expand=True)
        self.c_num_field = NumField(chk, self.c_num, step=1, minv=-1e9,
                                    maxv=1e9, width=6)
        self.c_num_field.pack(side="left", padx=(6, 0))
        self.label(cp, "\u201cany\u201d = always do \u201c✔ If true\u201d below.",
                   size=10, bold=False, fg="#666").pack(anchor="w")
        for v in (self.c_by, self.c_use, self.c_name):
            v.trace_add("write", lambda *a: self._show_count())
        self._show_count()

        # --- group panel (sub-steps)
        gp = self.group_panel = tk.Frame(self.area, bg=self.BG)
        self.label(gp, "Sub-steps (run top to bottom, each with all step "
                       "features):", size=11).pack(anchor="w")
        gf = tk.Frame(gp, bg=self.BG)
        gf.pack(fill="x", pady=4)
        self.gtree = ttk.Treeview(gf, columns=("n", "name", "step", "wait"),
                                  show="headings", height=4,
                                  selectmode="browse")
        for c, t_, w_, a_ in (("n", "#", 34, "center"),
                              ("name", "Name", 90, "w"),
                              ("step", "Step", 230, "w"),
                              ("wait", "Then wait", 80, "center")):
            self.gtree.heading(c, text=t_)
            self.gtree.column(c, width=sz(w_), anchor=a_,
                              stretch=(a_ == "w"))
        gsb = ttk.Scrollbar(gf, orient="vertical", command=self.gtree.yview)
        self.gtree.configure(yscrollcommand=gsb.set)
        self.gtree.pack(side="left", fill="x", expand=True)
        gsb.pack(side="right", fill="y")
        self.gtree.bind("<Double-1>", lambda e: self.g_edit())
        big_button(gp, "➕  Add sub-step", self.g_add, bg=GREEN, abg=GREEN_A,
                   size=12, pady=8).pack(fill="x", pady=(2, 4))
        gb = tk.Frame(gp, bg=self.BG)
        gb.pack(fill="x", pady=(0, 6))
        for k_, (t_, cmd) in enumerate((("✏ Edit", self.g_edit),
                                        ("🗑 Delete", self.g_delete),
                                        ("▲ Up", lambda: self.g_move(-1)),
                                        ("▼ Down", lambda: self.g_move(1)),
                                        ("⧉ Copy", self.g_copy),
                                        ("▶ Test", self.g_test))):
            soft_button(gb, t_, cmd, size=10, padx=3).grid(
                row=0, column=k_, sticky="ew", padx=2)
            gb.columnconfigure(k_, weight=1, uniform="g")
        self.label(gp, "Inside a group, a Read step's \u201cGo to step\u201d "
                       "means a sub-step number.", size=10, bold=False,
                   fg="#666").pack(anchor="w")
        self.g_refresh()

        # --- repeat for each value of a variable
        self.foreach = tk.StringVar(value=s.get("foreach", ""))
        fb = tk.Frame(gp, bg="#ecfeff", padx=sz(10), pady=sz(8),
                      highlightbackground="#a5f3fc", highlightthickness=1)
        fb.pack(fill="x", pady=(10, 0))
        self.label(fb, "🔁  Repeat for each value of a variable (optional)",
                   size=12).pack(anchor="w")
        fr_ = tk.Frame(fb, bg=fb["bg"])
        fr_.pack(fill="x", pady=4)
        fbtn = soft_button(fr_, "", None, size=12)

        def _fdraw(*a):
            n_ = self.foreach.get()
            if n_:
                vals = var_values(APP_VARS.get(n_, ""))
                fbtn.config(text=f"🏷  {n_}   ({len(vals)} values: "
                                 f"{', '.join(vals[:4])}"
                                 f"{'…' if len(vals) > 4 else ''})   ▾")
            else:
                fbtn.config(text="(off)   ▾  tap to choose a variable")

        def _fpick():
            names = sorted(APP_VARS, key=str.lower)
            if not names:
                messagebox.showinfo("Variables", "Make a variable first: "
                                    "🏷 Vars at the top of the main window "
                                    "(example: user = 0-10).", parent=self)
                return
            r_ = ChoicePicker(self, "Repeat for each", "Run this group once "
                              "for each value of:", ["(off)"] + names,
                              self.foreach.get() or "(off)").run()
            if r_:
                self.foreach.set("" if r_ == "(off)" else r_)
        fbtn.config(command=_fpick)
        self.foreach.trace_add("write", _fdraw)
        _fdraw()
        fbtn.pack(side="left", fill="x", expand=True)
        self.label(fb, "Example: variable user = 0-10, then a Link "
                       "https://mail.google.com/mail/u/{user}/ opens Gmail "
                       "user 0, 1, 2 … 10.", size=10, bold=False,
                   fg="#555").pack(anchor="w", fill="x")

        # --- 🎲 run only sometimes
        self.g_chance = tk.StringVar(value=fmt(s.get("chance", 100)))
        cb_ = tk.Frame(gp, bg="#fff7ed", padx=sz(10), pady=sz(8),
                       highlightbackground="#fed7aa", highlightthickness=1)
        cb_.pack(fill="x", pady=(10, 0))
        cr_ = tk.Frame(cb_, bg=cb_["bg"])
        cr_.pack(fill="x")
        self.label(cr_, "🎲 Run this group  ").pack(side="left")
        NumField(cr_, self.g_chance, step=5, minv=0, maxv=100, width=4
                 ).pack(side="left")
        self.label(cr_, " % of the time").pack(side="left")
        for t_ in (100, 70, 50, 30):
            soft_button(cr_, f"{t_}%", lambda v=t_: self.g_chance.set(v),
                        size=10, padx=5, pady=2).pack(side="left", padx=2)
        self.label(cb_, "Example: put Reply → AI → Paste → Send in this group "
                        "with 50% - it replies to about half of the mails "
                        "(random), else it skips to the next step.",
                   size=10, bold=False, fg="#555").pack(anchor="w")

        # --- run for each account
        self.accounts = json.loads(json.dumps(s.get("accounts", [])))
        self.acc_close = tk.BooleanVar(value=bool(s.get("acc_close", False)))
        ab = tk.Frame(gp, bg="#eef4ff", padx=sz(10), pady=sz(8),
                      highlightbackground="#c5d6f5", highlightthickness=1)
        ab.pack(fill="x", pady=(10, 4))
        self.label(ab, "👥  Run for each account (optional)", size=12
                   ).pack(anchor="w")
        self.label(ab, "The whole group runs once per account. Links inside "
                       "open in that account's browser profile, and Gmail "
                       "links switch to its Gmail account.", size=10,
                   bold=False, fg="#555").pack(anchor="w", fill="x")
        af = tk.Frame(ab, bg=ab["bg"])
        af.pack(fill="x", pady=4)
        self.atree = ttk.Treeview(af, columns=("n", "acc"), show="headings",
                                  height=4, selectmode="browse")
        self.atree.heading("n", text="#")
        self.atree.heading("acc", text="Account")
        self.atree.column("n", width=sz(34), anchor="center", stretch=False)
        self.atree.column("acc", width=sz(380), anchor="w", stretch=True)
        asb = ttk.Scrollbar(af, orient="vertical", command=self.atree.yview)
        self.atree.configure(yscrollcommand=asb.set)
        self.atree.pack(side="left", fill="x", expand=True)
        asb.pack(side="right", fill="y")
        self.atree.bind("<Double-1>", lambda e: self.a_edit())
        r1 = tk.Frame(ab, bg=ab["bg"])
        r1.pack(fill="x")
        for k_, (t_, cmd) in enumerate((("➕ Add", self.a_add),
                                        ("✏ Edit", self.a_edit),
                                        ("🗑 Delete", self.a_delete),
                                        ("✖ Clear all", self.a_clear))):
            soft_button(r1, t_, cmd, size=10, padx=3).grid(
                row=0, column=k_, sticky="ew", padx=2, pady=2)
            r1.columnconfigure(k_, weight=1, uniform="a")
        r2 = tk.Frame(ab, bg=ab["bg"])
        r2.pack(fill="x")
        soft_button(r2, "➕ All Chrome profiles",
                    lambda: self.a_all("Chrome"), size=10, padx=3
                    ).grid(row=0, column=0, sticky="ew", padx=2, pady=2)
        soft_button(r2, "➕ All Edge profiles",
                    lambda: self.a_all("Edge"), size=10, padx=3
                    ).grid(row=0, column=1, sticky="ew", padx=2, pady=2)
        r2.columnconfigure(0, weight=1, uniform="b")
        r2.columnconfigure(1, weight=1, uniform="b")
        r3 = tk.Frame(ab, bg=ab["bg"])
        r3.pack(fill="x", pady=(2, 0))
        self.a_n = tk.StringVar(value="5")
        self.label(r3, "Gmail accounts in one browser: ", bold=False
                   ).pack(side="left")
        NumField(r3, self.a_n, step=1, width=3).pack(side="left")
        soft_button(r3, "➕ Add u/0 … u/N", self.a_gmail_n, size=10, padx=6
                    ).pack(side="left", padx=6)
        Toggle(ab, "Close the browser window after each account "
                   "(Ctrl+Shift+W)", self.acc_close).pack(fill="x",
                                                          pady=(4, 0))
        self.label(ab, "In links you can also write {account} and {profile}.",
                   size=10, bold=False, fg="#666").pack(anchor="w")
        self.a_refresh()

        # --- AI (Gemini) panel
        ap = self.ai_panel = tk.Frame(self.area, bg=self.BG)
        isai = s.get("type") == "ai"
        self.ai_src = tk.StringVar(value={"whole": "Whole screen",
                                          "text": "Text / variable"}.get(
            s.get("ai_src"), "Screen box") if isai else "Screen box")
        self.ai_text = tk.StringVar(value=s.get("ai_text", "{read}")
                                    if isai else "{read}")
        self.ai_min = tk.StringVar(value=str(s.get("min_words", 10)
                                             if isai else 10))
        self.ai_save = tk.StringVar(value=s.get("save_as", "reply")
                                    if isai else "reply")
        self.ai_model = tk.StringVar(value=s.get("model", AI_DEFAULT_MODEL)
                                     if isai else AI_DEFAULT_MODEL)
        kb = tk.Frame(ap, bg="#f0fdf4", padx=sz(8), pady=sz(6))
        kb.pack(fill="x", pady=(0, 8))
        self.ai_keylbl = self.label(kb, "", size=11)
        self.ai_keylbl.pack(side="left")
        soft_button(kb, "🔑 Gemini key", self.ai_set_key, size=11, padx=10,
                    pady=4).pack(side="right")
        self._ai_keyshow()
        self.label(ap, "1) What should the AI read?").pack(anchor="w")
        Choice(ap, self.ai_src, ["Screen box", "Whole screen",
                                 "Text / variable"], cols=3, size=11
               ).pack(fill="x", pady=(2, 4))
        self.ai_boxrow = tk.Frame(ap, bg=self.BG)
        self.box_buttons(self.ai_boxrow).pack(fill="x", pady=(2, 2))
        self.label(self.ai_boxrow, "Draw the box around the mail text. It "
                   "is read with OCR.", size=10, bold=False, fg="#666"
                   ).pack(anchor="w")
        self.ai_txtrow = tk.Frame(ap, bg=self.BG)
        tk.Entry(self.ai_txtrow, textvariable=self.ai_text,
                 font=(FONT, sz(13)), **FIELD).pack(fill="x", ipady=sz(5))
        self.label(self.ai_txtrow, "Example: {read} (text from a Read step) "
                   "or any text with {variables}.", size=10, bold=False,
                   fg="#666").pack(anchor="w")
        self.ai_srcend = tk.Frame(ap, bg=self.BG, height=1)
        self.ai_srcend.pack(fill="x")
        self.label(ap, "2) What should it write?  ({text} = what it read)"
                   ).pack(anchor="w", pady=(8, 0))
        self.ai_prompt = tk.Text(ap, height=4, width=44, wrap="word",
                                 font=(FONT, sz(11)), **FIELD)
        self.ai_prompt.pack(fill="x", pady=(2, 2))
        self.ai_prompt.insert("1.0", s.get("prompt", AI_DEFAULT_PROMPT)
                              if isai else AI_DEFAULT_PROMPT)
        pr_ = tk.Frame(ap, bg=self.BG)
        pr_.pack(fill="x")
        for t_, txt_ in (("✉ Reply", AI_DEFAULT_PROMPT),
                         ("👍 Positive", "Write a warm, positive reply to "
                          "this email, at least {min} words. Only the reply "
                          "text.\n\nEmail:\n{text}"),
                         ("📝 Summary", "Summarize this in at least {min} "
                          "words. Only the summary.\n\n{text}")):
            soft_button(pr_, t_, lambda v=txt_: (
                self.ai_prompt.delete("1.0", "end"),
                self.ai_prompt.insert("1.0", v)), size=10, padx=6, pady=3
                        ).pack(side="left", padx=(0, 4))
        soft_button(pr_, "⌨", lambda: (self.ai_prompt.focus_set(),
                                       open_touch_keyboard()),
                    size=11, padx=8, pady=3).pack(side="right")
        mr = tk.Frame(ap, bg=self.BG)
        mr.pack(fill="x", pady=(8, 2))
        self.label(mr, "At least ").pack(side="left")
        NumField(mr, self.ai_min, step=5, minv=1, maxv=500, width=4
                 ).pack(side="left")
        self.label(mr, " words").pack(side="left")
        sr_ = tk.Frame(ap, bg=self.BG)
        sr_.pack(fill="x", pady=(4, 2))
        self.label(sr_, "3) Save the reply as  {").pack(side="left")
        tk.Entry(sr_, textvariable=self.ai_save, width=10,
                 font=(FONT, sz(13)), **FIELD).pack(side="left", ipady=sz(4))
        self.label(sr_, "}").pack(side="left")
        self.label(ap, "Then a 📋 Paste step with text {reply} types it into "
                       "the mail. (Saved only while the sequence runs.)",
                   size=10, bold=False, fg="#666").pack(anchor="w")
        mo = tk.Frame(ap, bg=self.BG)
        mo.pack(fill="x", pady=(8, 2))
        self.label(mo, "Model: ").pack(side="left")
        tk.Entry(mo, textvariable=self.ai_model, width=22,
                 font=(FONT, sz(12)), **FIELD).pack(side="left", ipady=sz(4))
        soft_button(mo, "🔄 Load models", self.ai_pick_model, size=10,
                    padx=6, pady=3).pack(side="left", padx=(6, 0))
        # --- 💬 ready replies
        rb = tk.Frame(ap, bg="#eff6ff", padx=sz(10), pady=sz(8),
                      highlightbackground="#bfdbfe", highlightthickness=1)
        rb.pack(fill="x", pady=(10, 2))
        self.label(rb, "💬 Ready replies (by words in the mail)",
                   size=12).pack(anchor="w")
        modes = list(READY_MODES.values())
        self.ai_rmode = tk.StringVar(value=READY_MODES.get(
            s.get("ready_mode", "fallback") if isai else "fallback",
            modes[0]))
        Choice(rb, self.ai_rmode, modes, cols=1, size=11).pack(fill="x",
                                                               pady=(2, 4))
        self.ai_ready = tk.Text(rb, height=5, width=44, wrap="word",
                                font=(FONT, sz(11)), **FIELD)
        self.ai_ready.pack(fill="x")
        self.ai_ready.insert("1.0", ready_text(s) if isai else "")
        self.label(rb, "One rule per line:   invoice | bill => Thanks, got "
                       "the invoice. || Received, thank you!\n"
                       "|| = more replies (one is picked at random) · "
                       "* => … = when no words match · {name} works · "
                       "\\n = new line", size=10, bold=False, fg="#555"
                   ).pack(anchor="w")
        soft_button(rb, "＋ Example rules", lambda: self.ai_ready.insert(
            "end", ("\n" if self.ai_ready.get("1.0", "end").strip() else "")
            + "invoice | payment | bill => Thank you, I have received it. "
              "I will check and get back to you soon. || Thanks for sending "
              "this, I will look at it today.\n"
              "meeting | call | schedule => Thanks for reaching out. That "
              "time works for me, please send the details.\n"
              "* => Thank you for your email. I will reply to you soon."),
            size=10, padx=6, pady=3).pack(anchor="w", pady=(4, 0))
        soft_button(ap, "▶ Test now (reads the screen, asks Gemini)",
                    self.ai_test).pack(anchor="w", pady=(8, 2))
        self.ai_out = tk.Label(ap, text="", bg="#f8fafc", fg="#1e293b",
                               justify="left", anchor="w",
                               font=(FONT, sz(11)), wraplength=sz(560),
                               padx=8, pady=6)
        self.ai_src.trace_add("write", lambda *a: self._ai_show())
        self._ai_show()

        # --- if variable panel
        ip = self.if_panel = tk.Frame(self.area, bg=self.BG)
        self.i_var = tk.StringVar(value=s.get("var", "") if
                                  s.get("type") == "if" else "")
        self.i_op = tk.StringVar(value=s.get("op", "=") if
                                 s.get("type") == "if" else "=")
        self.i_val = tk.StringVar(value=str(s.get("value", "")) if
                                  s.get("type") == "if" else "")
        self.label(ip, "Check a variable, then choose what happens.",
                   size=11, bold=False, fg="#555").pack(anchor="w")
        ir = tk.Frame(ip, bg=self.BG)
        ir.pack(fill="x", pady=(6, 2))
        self.label(ir, "If  ").pack(side="left")
        tk.Entry(ir, textvariable=self.i_var, width=10, font=(FONT, sz(14)),
                 **FIELD).pack(side="left", ipady=sz(5))

        def _ipick():
            names = sorted(set(APP_VARS) | {"loop", "rep", "index", "count"},
                           key=str.lower)
            r_ = ChoicePicker(self, "Variable", "Which variable?", names,
                              self.i_var.get()).run()
            if r_:
                self.i_var.set(r_)
        soft_button(ir, "🏷▾", _ipick, size=11, padx=6, pady=3
                    ).pack(side="left", padx=(4, 8))
        Choice(ip, self.i_op, IF_OPS, cols=4, size=11).pack(fill="x",
                                                            pady=(2, 2))
        vr2 = tk.Frame(ip, bg=self.BG)
        vr2.pack(fill="x", pady=(2, 2))
        self.label(vr2, "value  ").pack(side="left")
        ie = tk.Entry(vr2, textvariable=self.i_val, font=(FONT, sz(14)),
                      **FIELD)
        ie.pack(side="left", fill="x", expand=True, ipady=sz(5))
        soft_button(vr2, "⌨", lambda: (ie.focus_set(), open_touch_keyboard()),
                    size=12, padx=10, pady=3).pack(side="left", padx=(6, 0))
        self.i_hint = self.label(ip, "", size=11, bold=False, fg="#4338ca")
        self.i_hint.pack(anchor="w", pady=(4, 0))
        self.label(ip, "Value can be a number, text, or another variable "
                       "like {last}.", size=10, bold=False, fg="#666"
                   ).pack(anchor="w")

        def _ih(*a):
            if self.i_op.get() == IF_CHANCE:
                self.i_hint.config(text=f"🎲 Yes {self.i_val.get() or '?'}% "
                                        f"of the time (random; the variable "
                                        f"is not used)")
                return
            self.i_hint.config(text=f"If  {self.i_var.get() or '?'}  "
                                    f"{self.i_op.get()}  "
                                    f"{self.i_val.get() or '?'}")
        for v_ in (self.i_var, self.i_op, self.i_val):
            v_.trace_add("write", _ih)
        _ih()

        # --- set variable panel
        vp = self.set_panel = tk.Frame(self.area, bg=self.BG)
        self.v_name = tk.StringVar(value=s.get("var", ""))
        self.v_op = tk.StringVar(value={"+": "➕ Add", "-": "➖ Subtract",
                                        "formula": "🧮 Formula"}.get(
            s.get("op_set", "="), "= Set to"))
        self.v_val = tk.StringVar(value=str(s.get("value", "1")))
        self.v_keep = tk.BooleanVar(value=bool(s.get("keep", False)))
        self.label(vp, "Change a variable while the sequence runs.",
                   size=11, bold=False, fg="#555").pack(anchor="w")
        self.label(vp, "Variable name:").pack(anchor="w", pady=(6, 0))
        nr = tk.Frame(vp, bg=self.BG)
        nr.pack(fill="x", pady=(2, 6))
        ne = tk.Entry(nr, textvariable=self.v_name, font=(FONT, sz(14)),
                      **FIELD)
        ne.pack(side="left", fill="x", expand=True, ipady=sz(6))

        def _vpick():
            names = sorted(set(APP_VARS) | {"count"}, key=str.lower)
            r_ = ChoicePicker(self, "Variable", "Which variable?",
                              names, self.v_name.get()).run()
            if r_:
                self.v_name.set(r_)
        soft_button(nr, "🏷 ▾", _vpick, size=12, padx=10, pady=4
                    ).pack(side="left", padx=(6, 0))
        self.label(vp, "What to do:").pack(anchor="w")
        Choice(vp, self.v_op, ["= Set to", "➕ Add", "➖ Subtract",
                               "🧮 Formula"], cols=4, size=11
               ).pack(fill="x", pady=(2, 6))
        self.v_lbl = self.label(vp, "")
        self.v_lbl.pack(anchor="w")
        vr = tk.Frame(vp, bg=self.BG)
        vr.pack(fill="x", pady=(2, 2))
        ve = tk.Entry(vr, textvariable=self.v_val, font=(FONT, sz(14)),
                      **FIELD)
        ve.pack(side="left", fill="x", expand=True, ipady=sz(6))
        soft_button(vr, "⌨", lambda: (ve.focus_set(), open_touch_keyboard()),
                    size=13, padx=12, pady=4).pack(side="left", padx=(6, 0))
        qk = tk.Frame(vp, bg=self.BG)
        qk.pack(fill="x", pady=(4, 2))
        for k_, (t_, op_, v_) in enumerate((("++  (add 1)", "➕ Add", "1"),
                                            ("--  (minus 1)", "➖ Subtract",
                                             "1"),
                                            ("+ loop", "➕ Add", "loop"),
                                            ("= 0  (reset)", "= Set to",
                                             "0"))):
            soft_button(qk, t_, lambda o=op_, v=v_: (self.v_op.set(o),
                                                     self.v_val.set(v)),
                        size=10, padx=4).grid(row=0, column=k_, sticky="ew",
                                              padx=2)
            qk.columnconfigure(k_, weight=1, uniform="q")
        self.v_hint = self.label(vp, "", size=10, bold=False, fg="#666")
        self.v_hint.pack(anchor="w", pady=(2, 4))
        Toggle(vp, "Keep the new value after the run (saved)", self.v_keep
               ).pack(fill="x", pady=(4, 2))
        self.label(vp, "Ready-made: {loop} = loop number, {rep} = repeat "
                       "number in a group, {index} = position in "
                       "\u201crepeat for each\u201d.", size=10, bold=False,
                   fg="#666").pack(anchor="w")

        def _vshow(*a):
            o = self.v_op.get()
            self.v_lbl.config(text={"➕ Add": "Add how much (number or "
                                              "formula):",
                                    "➖ Subtract": "Subtract how much:",
                                    "🧮 Formula": "Formula:"}.get(
                o, "New value (number or text, {other} works too):"))
            n_ = self.v_name.get() or "n"
            v_ = self.v_val.get() or "1"
            self.v_hint.config(text={
                "➕ Add": f"{n_} = {n_} + {v_}     ( {n_}++ when it is 1 )",
                "➖ Subtract": f"{n_} = {n_} - {v_}",
                "🧮 Formula": f"{n_} = {v_}      e.g.  {n_}*2 + 1   or   "
                              f"min({n_}+1, 10)"}.get(
                o, f"{n_} = {v_}"))
        for v_ in (self.v_op, self.v_name, self.v_val):
            v_.trace_add("write", _vshow)
        _vshow()

        # --- paste panel
        pp = self.paste_panel = tk.Frame(self.area, bg=self.BG)
        self.p_toggle = Toggle(pp, "Click a spot first (e.g. the text box)",
                               self.p_click)
        self.p_toggle.pack(fill="x")
        self.p_click_row = tk.Frame(pp, bg=self.BG)
        soft_button(self.p_click_row, "📍 Pick spot to click",
                    lambda: self.pick_into(self.cx, self.cy)
                    ).pack(side="left")
        self.label(self.p_click_row, "  X ").pack(side="left")
        NumField(self.p_click_row, self.cx, step=1, maxv=99999, width=5
                 ).pack(side="left")
        self.label(self.p_click_row, " Y ").pack(side="left")
        NumField(self.p_click_row, self.cy, step=1, maxv=99999, width=5
                 ).pack(side="left")
        self.p_click.trace_add("write", lambda *a: self._show_paste())

        self.label(pp, "What to paste:").pack(anchor="w", pady=(8, 0))
        Choice(pp, self.p_source, ["Same text every time",
                                   "Pick by reading screen"], cols=2
               ).pack(fill="x", pady=(2, 6))
        self.p_source.trace_add("write", lambda *a: self._show_paste())

        self.p_fixed = tk.Frame(pp, bg=self.BG)
        self.p_textbox = tk.Text(self.p_fixed, height=3, font=(FONT, sz(13)),
                                 **FIELD, wrap="word")
        self.p_textbox.insert("1.0", self.p_text0)
        self.p_textbox.pack(fill="x")

        self.p_ocr = tk.Frame(pp, bg=self.BG)
        self.box_buttons(self.p_ocr).pack(fill="x")
        soft_button(self.p_ocr, "📍 or pick just a point (centre)",
                    lambda: self.pick_into(self.x, self.y), size=11
                    ).pack(anchor="w", pady=(4, 0))
        r1 = tk.Frame(self.p_ocr, bg=self.BG)
        r1.pack(anchor="w", pady=4)
        self.label(r1, "X ").pack(side="left")
        NumField(r1, self.x, step=1, maxv=99999, width=5).pack(side="left")
        self.label(r1, "  Y ").pack(side="left")
        NumField(r1, self.y, step=1, maxv=99999, width=5).pack(side="left")
        r2 = tk.Frame(self.p_ocr, bg=self.BG)
        r2.pack(anchor="w", pady=(0, 4))
        self.label(r2, "Area W ").pack(side="left")
        NumField(r2, self.aw, step=20, minv=20, maxv=2000, width=4
                 ).pack(side="left")
        self.label(r2, "  H ").pack(side="left")
        NumField(r2, self.ah, step=10, minv=10, maxv=1200, width=4
                 ).pack(side="left")
        Choice(self.p_ocr, self.method, ["Auto", "Windows text",
                                         "OCR (picture)"], cols=3, size=11
               ).pack(fill="x", pady=(0, 4))
        self.label(self.p_ocr, "Pairs: if the text …  →  paste:"
                   ).pack(anchor="w", pady=(4, 0))
        Choice(self.p_ocr, self.p_mode, ["Contains", "Equals", "Regex"],
               cols=3, size=11).pack(fill="x", pady=(2, 4))
        self.pairs_box = tk.Frame(self.p_ocr, bg=self.BG)
        self.pairs_box.pack(fill="x")
        self.pair_rows = []
        for pr in self.p_pairs0 or [{"find": "", "paste": ""}]:
            self.add_pair(pr.get("find", ""), pr.get("paste", ""))
        pr_btns = tk.Frame(self.p_ocr, bg=self.BG)
        pr_btns.pack(fill="x", pady=(4, 0))
        soft_button(pr_btns, "➕ Add pair", lambda: self.add_pair()
                    ).pack(side="left")
        soft_button(pr_btns, "🔍 Test read", self.test_paste_read
                    ).pack(side="left", padx=6)
        self.p_test = tk.StringVar(value="")
        tk.Label(self.p_ocr, textvariable=self.p_test, bg=self.BG,
                 fg="#0d47a1", font=(FONT, sz(11)), wraplength=sz(440),
                 justify="left", anchor="w").pack(fill="x", pady=(4, 0))
        self.label(self.p_ocr, "If nothing matches:").pack(anchor="w",
                                                          pady=(6, 0))
        Choice(self.p_ocr, self.p_nomatch, ["Paste default", "Skip", "Stop"],
               cols=3, size=11).pack(fill="x", pady=(2, 4))
        self.p_def_row = tk.Frame(self.p_ocr, bg=self.BG)
        self.label(self.p_def_row, "Default: ").pack(side="left")
        tk.Entry(self.p_def_row, textvariable=self.p_default,
                 font=(FONT, sz(13)), **FIELD
                 ).pack(side="left", fill="x", expand=True, ipady=sz(5))
        self.p_nomatch.trace_add("write", lambda *a: self._show_paste())
        self.p_tip = self.label(self.p_ocr, "Tip: {read} = the text it read, "
                                            "{number} = first number in it",
                                size=10, bold=False, fg="#666")
        self.p_tip.pack(anchor="w")

        self.p_after = tk.Frame(pp, bg=self.BG)
        self.p_after.pack(fill="x", pady=(8, 0))
        Toggle(self.p_after, "Press Enter after pasting", self.p_enter
               ).pack(fill="x")
        hr = tk.Frame(self.p_after, bg=self.BG)
        hr.pack(fill="x", pady=(6, 0))
        self.label(hr, "How:  ").pack(side="left")
        Choice(hr, self.p_how, ["Paste (Ctrl+V)", "Type letters"], cols=2,
               size=11).pack(side="left", fill="x", expand=True)
        self._show_paste()

        # --- then wait (all)
        self.after_panel = self.wait_row(b, self.amin, self.amax,
                                         "Then wait before next step (sec):")
        self.after_panel.pack(anchor="w", pady=(12, 0))

        self.type.trace_add("write", lambda *a: self.show())
        self.show()
        self.footer()

    def kind(self):
        return {"🖱 Click": "click", "⌨ Key": "key", "🔗 Link": "link",
                "⏱ Wait": "wait", "🔍 Read": "read",
                "📋 Paste": "paste", "🗂 Group": "group",
                "🎯 Find": "find", "🔢 Count": "count",
                "🧮 Set var": "set", "🔀 If var": "if",
                "🤖 AI reply": "ai"}[self.type.get()]

    def _show_count(self):
        if not hasattr(self, "c_n_hint"):
            return
        reading = self.c_by.get().startswith("Reading")
        self.c_kw_lbl.config(text="Optional pattern (Regex; a ( ) group picks "
                                  "the number):" if reading else
                             "Word to count:")
        self.c_hint.config(
            text="e.g. (\\d[\\d,]*)\\s+unread  ·  \u201c1,23 unread\u201d → 123  "
                 "·  leave empty = first number in the area" if reading else
            "Counts every place this word appears (e.g. 5 × \u201cunread\u201d).")
        if reading:
            self.c_mode_row.pack_forget()
        else:
            self.c_mode_row.pack(fill="x", pady=(0, 2), before=self.c_hint)
        for r in (self.c_step_row, self.c_seq_row, self.c_n_row,
                  self.c_n_hint):
            r.pack_forget()
        use = self.c_use.get()
        name = self.c_name.get().strip() or "count"
        if use != "Just save it":
            (self.c_step_row if use.startswith("Run a step")
             else self.c_seq_row).pack(fill="x", pady=(2, 0))
            self.c_n_row.pack(fill="x", pady=(2, 0))
            self.c_n_hint.config(text=f"N can be {name}, {name}/5 (rounds down), "
                                      f"ceil({name}/5), {name}-1, "
                                      f"min({name}, 10)… Empty = {name}.")
            self.c_n_hint.pack(anchor="w")

    def _count_step(self):
        reading = self.c_by.get().startswith("Reading")
        fs = self._find_step()
        fs.update(by="read" if reading else "count",
                  save_as=self.c_name.get().strip() or "count")
        if reading:
            fs["fmode"] = "regex"
        return fs

    def test_count(self):
        cs = self._count_step()
        if cs["by"] == "count" and not cs["keyword"]:
            self.c_test.set("Type the word to count first")
            return
        wins = self.chain()
        for w in wins:
            w.withdraw()
        self.update()
        time.sleep(0.35)
        value, ms, src, err = count_on_screen(cs)

        def back():
            for w in reversed(wins):
                w.deiconify()
            self.lift()

        if ms and cs["by"] == "count":
            show_find_overlay(wins[-1], ms, None, 3.5)
            self.after(3600, back)
        else:
            back()
        src = {"uia": "Windows text", "ocr": "OCR"}.get(src, src)
        if value is None:
            self.c_test.set("No number found" + (f" ({err[:100]})" if err else ""))
        else:
            self.c_test.set(f"{cs['save_as']} = {fmt(value)}"
                            + (f"   ({len(ms)} found, {src})"
                               if cs["by"] == "count" else f"   ({src})"))

    # ----- AI step helpers
    def _ai_keyshow(self):
        self.ai_keylbl.config(text="🔑 Gemini key: ✔ saved" if GEMINI["key"]
                              else "🔑 Gemini key: ✖ not set yet",
                              fg="#059669" if GEMINI["key"] else RED)

    def ai_set_key(self):
        r = GeminiKeyDialog(self).run()
        if r is not None:
            GEMINI["key"] = r
            if APP_REF:
                APP_REF[0]._save_settings()
            self._ai_keyshow()

    def _ai_show(self):
        self.ai_boxrow.pack_forget()
        self.ai_txtrow.pack_forget()
        v = self.ai_src.get()
        if v == "Screen box":
            self.ai_boxrow.pack(fill="x", before=self.ai_srcend)
        elif v.startswith("Text"):
            self.ai_txtrow.pack(fill="x", before=self.ai_srcend)

    def ai_pick_model(self):
        try:
            names = gemini_models()
        except Exception as e:
            messagebox.showerror("Models", str(e), parent=self)
            return
        if not names:
            messagebox.showinfo("Models", "No models found.", parent=self)
            return
        names.sort(key=lambda n: (("flash" not in n), n))
        r_ = ChoicePicker(self, "Gemini model", "Choose a model (flash = "
                          "fast & cheap):", names, self.ai_model.get()).run()
        if r_:
            self.ai_model.set(r_)

    def _ai_step(self):
        return {"ai_src": {"Whole screen": "whole",
                           "Text / variable": "text"}.get(self.ai_src.get(),
                                                          "box"),
                "ai_text": self.ai_text.get(),
                "prompt": self.ai_prompt.get("1.0", "end").strip()
                or AI_DEFAULT_PROMPT,
                "min_words": max(1, int(fnum(self.ai_min.get(), 10))),
                "save_as": self.ai_save.get().strip() or "reply",
                "model": self.ai_model.get().strip() or AI_DEFAULT_MODEL,
                "x": int(fnum(self.x.get())), "y": int(fnum(self.y.get())),
                "aw": int(fnum(self.aw.get(), 600)),
                "ah": int(fnum(self.ah.get(), 300)),
                **self._ai_ready()}

    def _ai_ready(self):
        rules, dflt = ready_parse(self.ai_ready.get("1.0", "end"))
        if not rules and not dflt:
            return {}
        mode = {v: k for k, v in READY_MODES.items()}.get(
            self.ai_rmode.get(), "fallback")
        out = {"ready_mode": mode}
        if rules:
            out["ready"] = rules
        if dflt:
            out["ready_default"] = dflt
        return out

    def ai_test(self):
        try:
            st = self._ai_step()
        except ValueError as e:
            messagebox.showerror("Ready replies", str(e), parent=self)
            return
        self.ai_out.pack(fill="x", pady=(2, 4))
        self.ai_out.config(text="⏳ Reading the screen and asking Gemini…",
                           fg="#555")
        self.withdraw()
        self.update()
        time.sleep(0.4)

        def work():
            text, ready_ = "", ""
            try:
                text = ai_source_text(st, APP_VARS)
                if st.get("ready") or st.get("ready_default"):
                    r_, why_ = ready_pick(st, text)
                    ready_ = (f"\n\n💬 {why_}: {r_}" if r_ else
                              "\n\n💬 no ready reply matches this text")
                if st.get("ready_mode") == "only":
                    msg = f"✔ Read {len(text.split())} words.{ready_}"
                else:
                    rep_ = ai_reply(text, st["prompt"], st["min_words"],
                                    st["model"])
                    msg = (f"✔ Read {len(text.split())} words.\n\n🤖 "
                           f"{{{st['save_as']}}} = {rep_}\n\n"
                           f"({len(rep_.split())} words){ready_}")
                col = "#1e293b"
            except Exception as e:
                msg, col = f"✖ {e}{ready_}", RED
            self.after(0, lambda: (self.deiconify(), self.ai_out.config(
                text=msg, fg=col)))
        threading.Thread(target=work, daemon=True).start()

    def _show_goto(self, var, frame, qframe, after):
        frame.pack_forget()
        qframe.pack_forget()
        pr = getattr(qframe, "_proj_row", None)
        if pr is not None:
            pr.pack_forget()
        if var.get() == "Go to step":
            frame.pack(after=after, anchor="w", pady=(4, 0))
        elif var.get() in ("Go to sequence", "Run sequence & return"):
            qframe.pack(after=after, fill="x", pady=(4, 0))
        elif var.get() == "Open project" and pr is not None:
            pr.pack(after=after, fill="x", pady=(4, 0))

    def _show_look(self):
        if not hasattr(self, "f_boxrow"):
            return
        pic = self.f_look.get().endswith("Picture")
        self.f_words.pack_forget()
        self.f_pic.pack_forget()
        (self.f_pic if pic else self.f_words).pack(fill="x",
                                                   before=self.f_boxrow)
        self._thumb()

    def _thumb(self):
        if not self.f_img:
            self.f_thumb.config(image="", text="no picture yet", width=14)
            return
        try:
            ph = tk.PhotoImage(data=self.f_img)
            k = max(1, -(-max(ph.width(), ph.height()) // 220))
            if k > 1:
                ph = ph.subsample(k, k)
            self._thumb_ph = ph
            self.f_thumb.config(image=ph, text="", width=0)
        except Exception:
            self.f_thumb.config(image="", text="(picture)", width=14)

    def cut_picture(self):
        """✂ Drag a box round the icon - its picture is saved in the step."""
        self.grab_release()
        wins = self.chain()

        def done(box):
            def back():
                for w in reversed(wins[1:]):
                    w.deiconify()
                self.deiconify()
                self.lift()
                self.grab_set()
            if not box:
                return back()

            def grab():
                try:
                    self.f_img, w_, h_ = cut_picture(*[int(v) for v in box])
                    self.f_imgwh = (w_, h_)
                except Exception as e:
                    back()
                    messagebox.showerror("Picture", str(e), parent=self)
                    return
                back()
                self._thumb()
            self.after(250, grab)              # the dim screen goes first
        draw_box_on_screen(wins[-1], done, hide=wins)

    def _show_find(self):
        if not hasattr(self, "f_after_area"):
            return
        if self.f_whole.get():
            self.f_area.pack_forget()
        else:
            self.f_area.pack(fill="x", pady=(4, 0), before=self.f_after_area)
        for r in (self.f_num_row, self.f_near_row, self.f_word_row):
            r.pack_forget()
        w = self.f_which.get()
        row = {"Number": self.f_num_row, "Nearest to spot": self.f_near_row,
               "Next to word": self.f_word_row}.get(w)
        if row:
            row.pack(fill="x", pady=(2, 0), before=self.f_click_lbl)

    def _find_step(self):
        pic = self.f_look.get().endswith("Picture")
        extra = ({"look": "picture", "img": self.f_img,
                  "img_w": self.f_imgwh[0], "img_h": self.f_imgwh[1],
                  "conf": max(50, min(100, fnum(self.f_conf.get(), 85))),
                  "scales": self.f_scales.get()} if pic else {})
        return dict(extra, **{"keyword": self.f_kw.get().strip(),
                "not_kw": self.f_not.get().strip(),
                "fmode": self.f_mode.get().lower(),
                "whole": self.f_whole.get(),
                "x": int(fnum(self.x.get())), "y": int(fnum(self.y.get())),
                "aw": int(fnum(self.aw.get(), 300)),
                "ah": int(fnum(self.ah.get(), 60)),
                "method": {"Windows text": "uia",
                           "OCR (picture)": "ocr"}.get(self.method.get(),
                                                       "auto"),
                "which": {"Last": "last", "Number": "number",
                          "Nearest to spot": "nearest",
                          "Next to word": "next to word",
                          "Random (new each time)": "random"}.get(
                    self.f_which.get(), "first"),
                "n": max(1, int(fnum(self.f_n.get(), 1))),
                "nx": int(fnum(self.nx.get())), "ny": int(fnum(self.ny.get())),
                "near": self.f_near.get().strip(),
                "button": self.btn.get(),
                "dx": int(fnum(self.f_dx.get())),
                "dy": int(fnum(self.f_dy.get()))})

    def test_find(self):
        fs = self._find_step()
        if not fs["keyword"]:
            self.f_test.set("Type a word first")
            return
        wins = self.chain()
        for w in wins:
            w.withdraw()
        self.update()
        time.sleep(0.35)
        target, ms, src, err = find_targets(fs)

        def back():
            for w in reversed(wins):
                w.deiconify()
            self.lift()

        if ms:
            show_find_overlay(self.parent if not isinstance(self.parent,
                                                            Dialog)
                              else wins[-1], ms, target, 3.5)
            self.after(3600, back)
        else:
            back()
        src = {"uia": "Windows text", "ocr": "OCR"}.get(src, src)
        if not ms:
            self.f_test.set("Not found" + (f" ({err[:120]})" if err else ""))
        elif target is None:
            self.f_test.set(f"Found {len(ms)} [{src}], but none fits your "
                            f"choice (e.g. number too big / word not found)")
        else:
            k = ms.index(target) + 1
            l, t, r, b = target["rect"]
            self.f_test.set(
                f"Found {len(ms)} [{src}] → will click #{k} "
                f"\u201c{target['text'][:40]}\u201d at "
                f"({int((l + r) / 2) + fs['dx']}, {int((t + b) / 2) + fs['dy']})")

    def _show_match(self):
        self.pat_row.pack_forget()
        self.num_row.pack_forget()
        m = self.mmode.get()
        hints = {"Contains": "Matches if the text has this word/phrase "
                             "(empty = any text).  Several words: put | "
                             "between them (unread | new mail).",
                 "Equals": "Matches only if the text is exactly this.  "
                           "Several words: put | between them.",
                 "Regex": "Pattern, e.g.  ^Score\\s*\\d+   or   "
                          "done|finished",
                 "Number": "Uses the first number found in the text."}
        self.hint.config(text=hints.get(m, ""))
        self.hint.pack(anchor="w")
        self.allw_row.pack_forget()
        if m == "Number":
            self.num_row.pack(anchor="w", pady=(2, 0), before=self.hint)
        else:
            self.pat_row.pack(fill="x", pady=(2, 0), before=self.hint)
            if m in ("Contains", "Equals"):
                self.allw_row.pack(fill="x", pady=(4, 0), after=self.hint)

    def _read_rule(self):
        return {"mmode": self.mmode.get().lower(),
                "pattern": self.pattern.get(), "op": self.op.get(),
                "num": fnum(self.num.get()),
                "allw": self.allw_txt.get().startswith("All")}

    def test_read(self):
        method = {"Windows text": "uia", "OCR (picture)": "ocr"}.get(
            self.method.get(), "auto")
        rule = self._read_rule()
        wins = self.chain()
        for w in wins:
            w.withdraw()
        self.update()
        time.sleep(0.35)
        text, src, err = read_screen_text(
            method, fnum(self.x.get()), fnum(self.y.get()),
            fnum(self.aw.get(), 300), fnum(self.ah.get(), 60),
            want=lambda t: text_matches(rule, t))
        for w in wins:
            w.deiconify()
        self.lift()
        if text:
            ok = text_matches(rule, text)
            src = {"uia": "Windows text", "ocr": "OCR"}.get(src, src)
            self.read_result.set(f"[{src}] \u201c{text[:120]}\u201d  →  "
                                 + ("✔ matches" if ok else "✖ no match"))
        else:
            self.read_result.set("No text found" + (f" ({err})" if err
                                                     else ""))

    # ---- group sub-steps
    def g_refresh(self, select=None):
        self.gtree.delete(*self.gtree.get_children())
        for k, st in enumerate(self.g_steps):
            self.gtree.insert("", "end", iid=str(k), values=(
                k + 1, st.get("name", ""), describe(st),
                span(st.get("amin", 0), st.get("amax", 0)) + " s"))
        if select is not None and 0 <= select < len(self.g_steps):
            self.gtree.selection_set(str(select))
            self.gtree.see(str(select))

    def g_sel(self):
        sel = self.gtree.selection()
        return int(sel[0]) if sel else None

    # ----- accounts list of a group
    def a_refresh(self, select=None):
        self.atree.delete(*self.atree.get_children())
        for k, a in enumerate(self.accounts):
            self.atree.insert("", "end", iid=str(k),
                              values=(k + 1, account_text(a)))
        if select is not None and 0 <= select < len(self.accounts):
            self.atree.selection_set(str(select))
            self.atree.see(str(select))

    def _a_sel(self):
        sel = self.atree.selection()
        return int(sel[0]) if sel else None

    def a_add(self):
        a = AccountDialog(self).run()
        if a:
            self.accounts.append(a)
            self.a_refresh(len(self.accounts) - 1)

    def a_edit(self):
        i = self._a_sel()
        if i is None:
            return
        a = AccountDialog(self, self.accounts[i]).run()
        if a:
            self.accounts[i] = a
            self.a_refresh(i)

    def a_delete(self):
        i = self._a_sel()
        if i is not None:
            del self.accounts[i]
            self.a_refresh(min(i, len(self.accounts) - 1))

    def a_clear(self):
        if self.accounts and messagebox.askyesno(
                "Accounts", "Remove all accounts from the list?",
                parent=self):
            self.accounts = []
            self.a_refresh()

    def a_all(self, br):
        profs = browser_profiles(br)
        if not profs:
            messagebox.showinfo("Accounts", f"No {br} profiles were found on "
                                "this PC.", parent=self)
            return
        for d, nm in profs:
            self.accounts.append({"browser": br, "profile_dir": d,
                                  "profile_name": nm, "gmail": ""})
        self.a_refresh(len(self.accounts) - 1)

    def a_gmail_n(self):
        n = max(1, min(50, int(fnum(self.a_n.get(), 5))))
        for k in range(n):
            self.accounts.append({"browser": "", "profile_dir": "",
                                  "profile_name": "", "gmail": str(k)})
        self.a_refresh(len(self.accounts) - 1)

    def g_add(self):
        base = {"type": "click", "x": 0, "y": 0, "button": "Left",
                "times": 1, "tmin": 0.5, "tmax": 1, "amin": 0, "amax": 1}
        st = StepDialog(self, base, self.seq_names).run()
        if st:
            i = self.g_sel()
            pos = len(self.g_steps) if i is None else i + 1
            self.g_steps.insert(pos, st)
            self.g_refresh(pos)

    def g_edit(self):
        i = self.g_sel()
        if i is None:
            return
        st = StepDialog(self, self.g_steps[i], self.seq_names).run()
        if st:
            self.g_steps[i] = st
            self.g_refresh(i)

    def g_delete(self):
        i = self.g_sel()
        if i is not None:
            del self.g_steps[i]
            self.g_refresh(min(i, len(self.g_steps) - 1))

    def g_move(self, d):
        i = self.g_sel()
        if i is None:
            return
        j = i + d
        if 0 <= j < len(self.g_steps):
            self.g_steps[i], self.g_steps[j] = self.g_steps[j], self.g_steps[i]
            self.g_refresh(j)

    def g_test(self):
        """▶ Run the chosen sub-step once (this window hides meanwhile)."""
        i = self.g_sel()
        app = getattr(App, "inst", None)
        if i is None:
            messagebox.showinfo("KeyPresser", "Click a sub-step first, then "
                                "▶ Test.", parent=self)
            return
        if app is None:
            return
        if app.running():
            messagebox.showinfo("KeyPresser", "Stop KeyPresser first.",
                                parent=self)
            return
        try:
            st = validate_step(json.loads(json.dumps(self.g_steps[i])))
        except ValueError as e:
            messagebox.showerror("KeyPresser", str(e), parent=self)
            return
        if st.get("type") != "wait":
            st["amin"] = st["amax"] = 0
        self.withdraw()
        app._launch(lambda: app.work_sequence(
            {"steps": [st], "loops": 1, "delay": 1}, test=True))

        def back():
            if app.running():
                self.after(300, back)
            else:
                self.deiconify()
                self.lift()
        self.after(800, back)

    def g_copy(self):
        i = self.g_sel()
        if i is not None:
            self.g_steps.insert(i + 1, json.loads(json.dumps(self.g_steps[i])))
            self.g_refresh(i + 1)

    def add_pair(self, find="", paste=""):
        f = tk.Frame(self.pairs_box, bg=self.BG)
        f.pack(fill="x", pady=2)
        fv, pv = tk.StringVar(value=find), tk.StringVar(value=paste)
        tk.Entry(f, textvariable=fv, font=(FONT, sz(12)), relief="solid",
                 bd=1, width=12).pack(side="left", fill="x", expand=True,
                                      ipady=sz(5))
        self.label(f, " → ").pack(side="left")
        tk.Entry(f, textvariable=pv, font=(FONT, sz(12)), relief="solid",
                 bd=1, width=16).pack(side="left", fill="x", expand=True,
                                      ipady=sz(5))
        row = (f, fv, pv)

        def remove():
            f.destroy()
            if row in self.pair_rows:
                self.pair_rows.remove(row)

        soft_button(f, "✖", remove, size=11, padx=8, pady=3
                    ).pack(side="left", padx=(4, 0))
        self.pair_rows.append(row)

    def _pairs(self):
        return [{"find": fv.get(), "paste": pv.get()}
                for _, fv, pv in self.pair_rows
                if fv.get().strip() or pv.get().strip()]

    def _show_paste(self):
        if not hasattr(self, "p_after"):
            return
        self.p_click_row.pack_forget()
        self.p_fixed.pack_forget()
        self.p_ocr.pack_forget()
        if self.p_click.get():
            self.p_click_row.pack(fill="x", pady=(4, 0), after=self.p_toggle)
        if self.p_source.get().startswith("Pick"):
            self.p_ocr.pack(fill="x", before=self.p_after)
        else:
            self.p_fixed.pack(fill="x", before=self.p_after)
        if self.p_nomatch.get() == "Paste default":
            self.p_def_row.pack(fill="x", pady=(0, 4), before=self.p_tip)
        else:
            self.p_def_row.pack_forget()

    def test_paste_read(self):
        method = {"Windows text": "uia", "OCR (picture)": "ocr"}.get(
            self.method.get(), "auto")
        mode = self.p_mode.get().lower()
        pairs = self._pairs()
        wins = self.chain()
        for w in wins:
            w.withdraw()
        self.update()
        time.sleep(0.35)
        text, src, err = read_screen_text(
            method, fnum(self.x.get()), fnum(self.y.get()),
            fnum(self.aw.get(), 300), fnum(self.ah.get(), 60),
            want=lambda t: any(pair_matches(mode, p["find"], t)
                               for p in pairs))
        for w in wins:
            w.deiconify()
        self.lift()
        if not text:
            self.p_test.set("No text found" + (f" ({err})" if err else ""))
            return
        hit = next((p for p in pairs if pair_matches(mode, p["find"], text)),
                   None)
        res = (f"→ would paste \u201c{fill_placeholders(hit['paste'], text)}"
               f"\u201d" if hit else f"→ no pair matches "
               f"({self.p_nomatch.get().lower()})")
        self.p_test.set(f"Read: \u201c{text[:100]}\u201d  {res}")

    def show(self):
        for p in (self.click_panel, self.key_panel, self.repeat_panel,
                  self.link_panel, self.read_panel, self.paste_panel,
                  self.group_panel, self.find_panel, self.count_panel,
                  self.set_panel, self.if_panel, self.ai_panel,
                  self.after_match):
            p.pack_forget()
        k = self.kind()
        if k == "click":
            self.click_panel.pack(fill="x")
            self.repeat_panel.pack(fill="x")
        elif k == "key":
            self.key_panel.pack(fill="x")
            self.repeat_panel.pack(fill="x")
        elif k == "link":
            self.link_panel.pack(fill="x")
        elif k == "read":
            self.read_panel.pack(fill="x")
            self.yes_title.set("✔ If it matches:")
            self.no_title.set("✖ If not:")
            self.after_match.pack(fill="x")
        elif k == "find":
            self.find_panel.pack(fill="x")
            self._show_look()
            self.yes_title.set("✔ If found (after clicking it):")
            self.no_title.set("✖ If not found:")
            self.after_match.pack(fill="x")
        elif k == "count":
            self.count_panel.pack(fill="x")
            self.yes_title.set("✔ If the check is true:")
            self.no_title.set("✖ If not (or no number found):")
            self.after_match.pack(fill="x")
        elif k == "paste":
            self.paste_panel.pack(fill="x")
        elif k == "set":
            self.set_panel.pack(fill="x")
        elif k == "ai":
            self.ai_panel.pack(fill="x")
            self.yes_title.set("✔ If the AI wrote a reply:")
            self.no_title.set("✖ If it failed (no key, no internet …):")
            self.after_match.pack(fill="x")
        elif k == "if":
            self.if_panel.pack(fill="x")
            self.yes_title.set("✔ If true:")
            self.no_title.set("✖ If not:")
            self.after_match.pack(fill="x")
        elif k == "group":
            self.group_panel.pack(fill="x")
            self.repeat_panel.pack(fill="x")

    def ok(self):
        k = self.kind()
        amin, amax = sorted((max(0, fnum(self.amin.get())),
                             max(0, fnum(self.amax.get()))))
        st = {"type": k, "amin": amin, "amax": amax,
              "name": self.name.get().strip(),
              "run": ("once" if self.run_mode.get().startswith("Only")
                      else "every")}
        if k == "group":
            if not self.g_steps:
                messagebox.showerror("Step", "Add at least one sub-step",
                                     parent=self)
                return
            st["steps"] = self.g_steps
            if self.foreach.get():
                st["foreach"] = self.foreach.get()
            gch_ = max(0, min(100, fnum(self.g_chance.get(), 100)))
            if gch_ < 100:
                st["chance"] = gch_
            if self.accounts:
                st["accounts"] = self.accounts
                st["acc_close"] = self.acc_close.get()
        if k in ("click", "key", "group"):
            tmin, tmax = sorted((max(0, fnum(self.tmin.get())),
                                 max(0, fnum(self.tmax.get()))))
            tv = self.times.get().strip() or "1"
            try:
                times = max(1, int(float(tv)))
                st.pop("times_expr", None)
            except ValueError:
                try:
                    check_formula(tv)
                except (ValueError, SyntaxError) as e:
                    messagebox.showerror(
                        "Step", f"\u201cHow many times\u201d must be a number or "
                                f"a formula like n/10.\n\n{e}", parent=self)
                    return
                times = 1
                st["times_expr"] = tv
            st.update(times=times, tmin=tmin, tmax=tmax)
        if k == "click":
            st.update(x=int(fnum(self.x.get())), y=int(fnum(self.y.get())),
                      button=self.btn.get())
        elif k == "key":
            any_ = self.key_any.get().strip()
            if any_:
                try:
                    parse_keys(any_)
                except ValueError as e:
                    messagebox.showerror("Step", f"Key: {e}", parent=self)
                    return
            st["key"] = any_ or self.key.get()
        elif k == "read":
            st.update(x=int(fnum(self.x.get())), y=int(fnum(self.y.get())),
                      aw=int(fnum(self.aw.get(), 300)),
                      ah=int(fnum(self.ah.get(), 60)),
                      method={"Windows text": "uia",
                              "OCR (picture)": "ocr"}.get(self.method.get(),
                                                          "auto"),
                      timeout=max(0, fnum(self.timeout.get())),
                      on_yes=self.on_yes.get(),
                      yes_step=max(1, int(fnum(self.yes_step.get(), 1))),
                      on_no=self.on_no.get(),
                      no_step=max(1, int(fnum(self.no_step.get(), 1))),
                      yes_seq=self.yes_seq.get(), no_seq=self.no_seq.get(),
                      save_as=self.save_as.get().strip(),
                      **self._read_rule())
            if st["save_as"] and not VAR_RE.match(st["save_as"]):
                messagebox.showerror("Step", "The name to save the number as "
                                     "must be one word, like n or unread",
                                     parent=self)
                return
            if st["mmode"] == "regex":
                try:
                    re.compile(st["pattern"])
                except re.error as e:
                    messagebox.showerror("Step", f"Regex problem: {e}",
                                         parent=self)
                    return
        elif k == "set":
            nm_ = self.v_name.get().strip()
            if not VAR_RE.match(nm_):
                messagebox.showerror("Step", "Variable name: start with a "
                                     "letter, then letters / numbers / _",
                                     parent=self)
                return
            op_ = {"➕ Add": "+", "➖ Subtract": "-",
                   "🧮 Formula": "formula"}.get(self.v_op.get(), "=")
            if op_ == "formula":
                try:
                    check_formula(self.v_val.get())
                except (ValueError, SyntaxError) as e:
                    messagebox.showerror("Step", f"Formula problem: {e}",
                                         parent=self)
                    return
            st.update(var=nm_, op_set=op_, value=self.v_val.get(),
                      keep=self.v_keep.get())
        elif k == "count":
            st.update(self._count_step())
            st.update(use={"Run a step N times": "step",
                           "Run a sequence N times": "seq"}.get(
                          self.c_use.get(), "save"),
                      use_step=max(1, int(fnum(self.c_step.get(), 1))),
                      use_seq=self.c_seq.get(),
                      use_n=self.c_formula.get().strip(),
                      op=self.c_op.get(), num=fnum(self.c_num.get()),
                      timeout=max(0, fnum(self.timeout.get())),
                      on_yes=self.on_yes.get(),
                      yes_step=max(1, int(fnum(self.yes_step.get(), 1))),
                      on_no=self.on_no.get(),
                      no_step=max(1, int(fnum(self.no_step.get(), 1))),
                      yes_seq=self.yes_seq.get(), no_seq=self.no_seq.get())
            if not VAR_RE.match(st["save_as"]):
                messagebox.showerror("Step", "\u201cSave it as\u201d must be one "
                                     "word, like count or unread", parent=self)
                return
            if st["by"] == "count" and not st["keyword"]:
                messagebox.showerror("Step", "Type the word to count",
                                     parent=self)
                return
            if st["use_n"]:
                try:
                    check_formula(st["use_n"])
                except (ValueError, SyntaxError) as e:
                    messagebox.showerror("Step", f"N must be a number or a "
                                         f"formula like count/5.\n\n{e}",
                                         parent=self)
                    return
            if st["keyword"] and (st["fmode"] == "regex"):
                try:
                    re.compile(st["keyword"])
                except re.error as e:
                    messagebox.showerror("Step", f"Regex problem: {e}",
                                         parent=self)
                    return
        elif k == "find":
            st.update(self._find_step())
            st.update(timeout=max(0, fnum(self.timeout.get())),
                      on_yes=self.on_yes.get(),
                      yes_step=max(1, int(fnum(self.yes_step.get(), 1))),
                      on_no=self.on_no.get(),
                      no_step=max(1, int(fnum(self.no_step.get(), 1))),
                      yes_seq=self.yes_seq.get(), no_seq=self.no_seq.get())
            ch_ = max(0, min(100, fnum(self.f_chance.get(), 100)))
            if ch_ < 100:
                st["chance"] = ch_
            if st.get("look") == "picture" and not st.get("img"):
                messagebox.showerror("Step", "✂ Cut the picture to find "
                                     "first", parent=self)
                return
            if not st["keyword"] and st.get("look") != "picture":
                messagebox.showerror("Step", "Type the word to find",
                                     parent=self)
                return
            if st["fmode"] == "regex" and st.get("look") != "picture":
                try:
                    re.compile(st["keyword"])
                except re.error as e:
                    messagebox.showerror("Step", f"Regex problem: {e}",
                                         parent=self)
                    return
        elif k == "paste":
            ocr = self.p_source.get().startswith("Pick")
            st.update(click_first=self.p_click.get(),
                      cx=int(fnum(self.cx.get())), cy=int(fnum(self.cy.get())),
                      source="ocr" if ocr else "fixed",
                      text=self.p_textbox.get("1.0", "end-1c"),
                      x=int(fnum(self.x.get())), y=int(fnum(self.y.get())),
                      aw=int(fnum(self.aw.get(), 300)),
                      ah=int(fnum(self.ah.get(), 60)),
                      method={"Windows text": "uia",
                              "OCR (picture)": "ocr"}.get(self.method.get(),
                                                          "auto"),
                      pmode=self.p_mode.get().lower(), pairs=self._pairs(),
                      nomatch={"Skip": "skip", "Stop": "stop"}.get(
                          self.p_nomatch.get(), "default"),
                      default=self.p_default.get(), enter=self.p_enter.get(),
                      how="type" if self.p_how.get() == "Type letters"
                      else "paste")
            if ocr and not st["pairs"]:
                messagebox.showerror("Step", "Add at least one pair",
                                     parent=self)
                return
            if ocr and st["pmode"] == "regex":
                for pr in st["pairs"]:
                    try:
                        re.compile(pr["find"])
                    except re.error as e:
                        messagebox.showerror("Step", f"Regex problem in "
                                             f"\u201c{pr['find']}\u201d: {e}",
                                             parent=self)
                        return
        elif k == "link":
            url = fix_url(self.url.get())
            if not url:
                messagebox.showerror("Step", "Please enter a link",
                                     parent=self)
                return
            st["url"] = url
            st.update(self.browser_opts())
        if k == "ai":
            try:
                st.update(self._ai_step())
            except ValueError as e:
                messagebox.showerror("Step", str(e), parent=self)
                return
            if not VAR_RE.match(st["save_as"]):
                messagebox.showerror("Step", "Save as: a name like reply",
                                     parent=self)
                return
            st.update(on_yes=self.on_yes.get(),
                      yes_step=max(1, int(fnum(self.yes_step.get(), 1))),
                      on_no=self.on_no.get(),
                      no_step=max(1, int(fnum(self.no_step.get(), 1))),
                      yes_seq=self.yes_seq.get(), no_seq=self.no_seq.get())
        if k == "if":
            nm_ = self.i_var.get().strip()
            if self.i_op.get() == IF_CHANCE:
                v_ = fnum(self.i_val.get(), -1)
                if not 0 <= v_ <= 100:
                    messagebox.showerror("Step", "🎲 chance: write a number "
                                         "from 0 to 100 in value",
                                         parent=self)
                    return
                nm_ = nm_ or "chance"
            elif not VAR_RE.match(nm_):
                messagebox.showerror("Step", "Write the variable name to "
                                     "check (like user)", parent=self)
                return
            st.update(var=nm_, op=self.i_op.get(), value=self.i_val.get(),
                      on_yes=self.on_yes.get(),
                      yes_step=max(1, int(fnum(self.yes_step.get(), 1))),
                      on_no=self.on_no.get(),
                      no_step=max(1, int(fnum(self.no_step.get(), 1))),
                      yes_seq=self.yes_seq.get(), no_seq=self.no_seq.get())
        if k in ("read", "find", "count", "if", "ai"):
            for side, v_ in (("yes", self.yes_proj), ("no", self.no_proj)):
                if st.get(f"on_{side}") == "Open project":
                    if not v_.get():
                        messagebox.showerror("Step", "Choose the project to "
                                             "open", parent=self)
                        return
                    st[f"{side}_project"] = v_.get()
        if k in ("read", "find", "count", "if", "ai"):
            _ops = {"➕ Add": "+", "➖ Subtract": "-", "= Set to": "=",
                    "🧮 Formula": "formula"}
            for side, (vop, vnm, vval) in self.br_set.items():
                st.pop(f"{side}_set", None)
                if vop.get() == "No change":
                    continue
                nm_ = vnm.get().strip()
                if not VAR_RE.match(nm_):
                    messagebox.showerror(
                        "Step", f"\u201c{'If yes' if side == 'yes' else 'If not'}"
                        f"\u201d: write a variable name (like user)",
                        parent=self)
                    return
                if _ops[vop.get()] == "formula":
                    try:
                        check_formula(vval.get())
                    except (ValueError, SyntaxError) as e:
                        messagebox.showerror("Step", f"Formula: {e}",
                                             parent=self)
                        return
                st[f"{side}_set"] = {"var": nm_, "op": _ops[vop.get()],
                                     "value": vval.get()}
        self.result = st
        self.destroy()


class PointDialog(Dialog):
    def __init__(self, parent, p):
        super().__init__(parent, "Click point")
        self.x = tk.StringVar(value=str(p["x"]))
        self.y = tk.StringVar(value=str(p["y"]))
        self.btn = tk.StringVar(value=p.get("click", "Left"))
        self.min = tk.StringVar(value=fmt(p["min"]))
        self.max = tk.StringVar(value=fmt(p["max"]))
        b = self.body
        big_button(b, "📍  Pick the spot on screen",
                   lambda: self.pick_into(self.x, self.y), size=14,
                   pady=12).pack(fill="x")
        xy = tk.Frame(b, bg=self.BG)
        xy.pack(anchor="w", pady=8)
        self.label(xy, "X ").pack(side="left")
        NumField(xy, self.x, maxv=99999).pack(side="left")
        self.label(xy, "   Y ").pack(side="left")
        NumField(xy, self.y, maxv=99999).pack(side="left")
        self.label(b, "Click type:").pack(anchor="w")
        Choice(b, self.btn, CLICK_TYPES).pack(fill="x", pady=(2, 8))
        self.wait_row(b, self.min, self.max, "Click every (sec, random):"
                      ).pack(anchor="w")
        self.footer()

    def ok(self):
        a, c = sorted((max(0, fnum(self.min.get())),
                       max(0, fnum(self.max.get()))))
        self.result = {"x": int(fnum(self.x.get())),
                       "y": int(fnum(self.y.get())), "min": a, "max": c,
                       "click": self.btn.get()}
        self.destroy()


class LinkDialog(Dialog):
    def __init__(self, parent, l):
        super().__init__(parent, "Link")
        self.url = tk.StringVar(value=l["url"])
        self.mode = tk.StringVar(value="Open once" if l["mode"] == "once"
                                 else "Repeat")
        self.min = tk.StringVar(value=fmt(l["min"]))
        self.max = tk.StringVar(value=fmt(l["max"]))
        b = self.body
        self.url_row(b, self.url).pack(fill="x")
        self.browser_rows(b, l).pack(fill="x")
        self.label(b, "When:").pack(anchor="w", pady=(10, 0))
        Choice(b, self.mode, ["Open once", "Repeat"], cols=2
               ).pack(fill="x", pady=(2, 8))
        self.rep = self.wait_row(b, self.min, self.max,
                                 "Repeat every (sec, random):")
        self.mode.trace_add("write", lambda *a: self.show())
        self.show()
        self.footer()

    def show(self):
        if self.mode.get() == "Repeat":
            self.rep.pack(anchor="w")
        else:
            self.rep.pack_forget()

    def ok(self):
        url = fix_url(self.url.get())
        if not url:
            messagebox.showerror("Link", "Please enter a link", parent=self)
            return
        a, c = sorted((max(0, fnum(self.min.get())),
                       max(0, fnum(self.max.get()))))
        loop = self.mode.get() == "Repeat"
        if loop and c <= 0:
            messagebox.showerror("Link", "Repeat time must be more than 0",
                                 parent=self)
            return
        self.result = {"url": url, "mode": "loop" if loop else "once",
                       "min": a, "max": c}
        self.result.update(self.browser_opts())
        self.destroy()


class NameDialog(Dialog):
    def __init__(self, parent, title, value=""):
        super().__init__(parent, title)
        self.var = tk.StringVar(value=value)
        self.label(self.body, "Name:").pack(anchor="w")
        r = tk.Frame(self.body, bg=self.BG)
        r.pack(fill="x", pady=(2, 4))
        e = tk.Entry(r, textvariable=self.var, font=(FONT, sz(15)),
                     **FIELD, width=26)
        e.pack(side="left", fill="x", expand=True, ipady=sz(8))
        soft_button(r, "⌨", lambda: (e.focus_set(), open_touch_keyboard()),
                    size=13, padx=12, pady=6).pack(side="left", padx=(6, 0))
        e.focus_set()
        e.select_range(0, "end")
        self.bind("<Return>", lambda ev: self.ok())
        self.footer()

    def ok(self):
        v = self.var.get().strip()
        if not v:
            messagebox.showerror("Name", "Please type a name", parent=self)
            return
        self.result = v
        self.destroy()


class SeqListDialog(Dialog):
    """List of all sequences: open, new, rename, copy, delete, reorder."""

    def __init__(self, app):
        super().__init__(app.root, "My sequences")
        self.app = app
        self.label(self.body, "Tap a sequence, then tap Open.",
                   bold=False, fg="#555").pack(anchor="w")
        fr = tk.Frame(self.body, bg=self.BG)
        fr.pack(fill="both", expand=True, pady=6)
        self.tv = ttk.Treeview(fr, columns=("n", "name", "steps", "rep",
                                            "then"),
                               show="headings", height=7,
                               selectmode="browse")
        for c, t, w, a in (("n", "#", 40, "center"),
                           ("name", "Name", 260, "w"),
                           ("steps", "Steps", 80, "center"),
                           ("rep", "Repeat", 100, "center"),
                           ("then", "When finished", 150, "w")):
            self.tv.heading(c, text=t)
            self.tv.column(c, width=sz(w), anchor=a)
        sb = ttk.Scrollbar(fr, orient="vertical", command=self.tv.yview)
        self.tv.configure(yscrollcommand=sb.set)
        self.tv.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.tv.bind("<Double-1>", lambda e: self.ok())
        g = tk.Frame(self.body, bg=self.BG)
        g.pack(fill="x")
        for i, (t, cmd) in enumerate((("➕ New", self.new),
                                      ("✏ Rename", self.rename),
                                      ("⧉ Copy", self.copy),
                                      ("🗑 Delete", self.delete),
                                      ("▲ Up", lambda: self.move(-1)),
                                      ("▼ Down", lambda: self.move(1)),
                                      ("💾 Export all", self.export_all),
                                      ("📥 Import", self.import_file),
                                      ("📋 Copy all", self.copy_all),
                                      ("📋 Paste", self.paste_all),
                                      ("📤 Send to project", self.send_to),
                                      ("📥 Get from project", self.get_from),
                                      ("📁 Projects…", self.goto_projects))):
            soft_button(g, t, cmd).grid(row=i // 3, column=i % 3,
                                        sticky="ew", padx=3, pady=3)
        for c in range(3):
            g.columnconfigure(c, weight=1, uniform="b")
        self.info = self.label(self.body, "", size=10, bold=False,
                               fg="#059669")
        self.info.pack(anchor="w", pady=(4, 0))
        self.refresh(app.cur)
        self.footer()
        self.ok_btn.config(text="✔  Open")

    def footer(self):
        super().footer()
        self.ok_btn = self.foot.winfo_children()[0]

    def sel(self):
        s = self.tv.selection()
        return int(s[0]) if s else None

    def refresh(self, select=None):
        self.app._sync_loops()
        self.tv.delete(*self.tv.get_children())
        for i, sq in enumerate(self.app.seqs):
            lp = int(fnum(sq.get("loops", 0)))
            self.tv.insert("", "end", iid=str(i), values=(
                i + 1, ("▶ " if i == self.app.cur else "") + sq["name"],
                len(sq["steps"]), "forever" if lp == 0 else f"{lp} times",
                {"next": "→ next", "goto": f"→ {sq.get('then_seq', '?')}",
                 "project": f"→ 📁 {sq.get('then_project', '?')}"}.get(
                    sq.get("then"), "stop")))
        if select is not None and 0 <= select < len(self.app.seqs):
            self.tv.selection_set(str(select))
            self.tv.see(str(select))

    def unique(self, name):
        names = {s["name"].lower() for s in self.app.seqs}
        if name.lower() not in names:
            return name
        n = 2
        while f"{name} ({n})".lower() in names:
            n += 1
        return f"{name} ({n})"

    def new(self):
        name = NameDialog(self, "New sequence",
                          self.unique(f"Sequence {len(self.app.seqs) + 1}")
                          ).run()
        if name:
            self.app.seqs.append({"name": self.unique(name), "loops": "0",
                                  "steps": []})
            self.app._save_settings()
            self.refresh(len(self.app.seqs) - 1)

    def rename(self):
        i = self.sel()
        if i is None:
            return
        name = NameDialog(self, "Rename sequence",
                          self.app.seqs[i]["name"]).run()
        if name:
            old = self.app.seqs[i]["name"]
            self.app.seqs[i]["name"] = name
            for sq in self.app.seqs:          # keep links to it working
                if sq.get("then_seq") == old:
                    sq["then_seq"] = name
                for st in all_steps(sq["steps"]):
                    for k in ("yes_seq", "no_seq"):
                        if st.get(k) == old:
                            st[k] = name
            self.app.switch_seq(self.app.cur, save=False)
            self.app._save_settings()
            self.app._update_seq_btn()
            self.refresh(i)

    def copy(self):
        i = self.sel()
        if i is None:
            return
        src = self.app.seqs[i]
        self.app.seqs.insert(i + 1, {
            "name": self.unique(src["name"] + " copy"),
            "loops": src.get("loops", "0"),
            "steps": [dict(st) for st in src["steps"]]})
        if self.app.cur > i:
            self.app.cur += 1
        self.app._save_settings()
        self.refresh(i + 1)

    def delete(self):
        i = self.sel()
        if i is None:
            return
        if len(self.app.seqs) == 1:
            messagebox.showinfo("Delete", "You need at least one sequence.",
                                parent=self)
            return
        if not messagebox.askyesno(
                "Delete", f"Delete '{self.app.seqs[i]['name']}'?",
                parent=self):
            return
        del self.app.seqs[i]
        if self.app.cur == i:
            self.app.cur = -1
            self.app.switch_seq(min(i, len(self.app.seqs) - 1))
        elif self.app.cur > i:
            self.app.cur -= 1
        self.app._save_settings()
        self.refresh(min(i, len(self.app.seqs) - 1))

    def move(self, d):
        i = self.sel()
        if i is None:
            return
        j = i + d
        seqs = self.app.seqs
        if 0 <= j < len(seqs):
            seqs[i], seqs[j] = seqs[j], seqs[i]
            if self.app.cur == i:
                self.app.cur = j
            elif self.app.cur == j:
                self.app.cur = i
            self.app._save_settings()
            self.refresh(j)

    # ---- copy all / export / import
    def _all_data(self):
        self.app._sync_loops()
        return {"keypresser_sequences": 1,
                "seqs": json.loads(json.dumps(self.app.seqs))}

    def _add_seqs(self, data):
        """Add sequences from exported data; returns how many."""
        if isinstance(data, dict):
            data = data.get("seqs", [])
        if not isinstance(data, list):
            raise ValueError("not a KeyPresser sequences file")
        new = [q for q in data if isinstance(q, dict) and "steps" in q]
        if not new:
            raise ValueError("no sequences found")
        rename = {}
        for q in new:
            q.setdefault("name", "Imported")
            q.setdefault("loops", "0")
            nm = self.unique(q["name"])
            rename[q["name"]] = nm
            q["name"] = nm
            self.app.seqs.append(q)
        for q in new:                       # fix links between them
            if q.get("then_seq") in rename:
                q["then_seq"] = rename[q["then_seq"]]
            for st in all_steps(q["steps"]):
                for k in ("yes_seq", "no_seq"):
                    if st.get(k) in rename:
                        st[k] = rename[st[k]]
        self.app._save_settings()
        self.refresh(len(self.app.seqs) - 1)
        return len(new)

    def export_all(self):
        path = filedialog.asksaveasfilename(
            parent=self, title="Save all sequences",
            defaultextension=".json", initialfile="my_sequences.json",
            filetypes=[("Sequences", "*.json")])
        if path:
            try:
                with open(path, "w", encoding="utf-8") as f:
                    json.dump(self._all_data(), f, indent=1,
                              ensure_ascii=False)
                self.info.config(text=f"✔ Saved {len(self.app.seqs)} "
                                      f"sequences to {os.path.basename(path)}",
                                 fg="#059669")
            except Exception as e:
                self.info.config(text=f"✖ Could not save: {e}", fg=RED)

    def import_file(self):
        path = filedialog.askopenfilename(
            parent=self, title="Import sequences",
            filetypes=[("Sequences", "*.json"), ("All files", "*.*")])
        if path:
            try:
                with open(path, encoding="utf-8") as f:
                    k = self._add_seqs(json.load(f))
                self.info.config(text=f"✔ Imported {k} sequences",
                                 fg="#059669")
            except Exception as e:
                self.info.config(text=f"✖ Could not import: {e}", fg=RED)

    def _pick_project(self, title, text):
        names = [n for n in list_projects() if n != self.app.project]
        if not names:
            self.info.config(text="✖ There is no other project yet - make "
                                  "one with 📁 Projects… → New", fg=RED)
            return None
        return ChoicePicker(self, title, text, names).run()

    def send_to(self):
        """Copy this sequence (or all) into another project's file."""
        i = self.sel()
        if i is None:
            i = self.app.cur
        what = ChoicePicker(self, "Send to project", "What do you want to "
                            "copy?", [f"This one: {self.app.seqs[i]['name']}",
                                      f"All {len(self.app.seqs)} sequences"]
                            ).run()
        if not what:
            return
        tgt = self._pick_project("Send to project", "Copy into which "
                                 "project?")
        if not tgt:
            return
        src = (self.app.seqs if what.startswith("All")
               else [self.app.seqs[i]])
        data = read_project(tgt) or new_project_data()
        have = {q["name"].lower() for q in data.get("seqs", [])}
        # an empty "Sequence 1" in a new project is replaced
        if (len(data.get("seqs", [])) == 1 and
                not data["seqs"][0].get("steps")):
            data["seqs"], have = [], set()
        rename = {}
        new = json.loads(json.dumps(src))
        for q in new:
            nm, k = q["name"], 2
            while nm.lower() in have:
                nm, k = f"{q['name']} ({k})", k + 1
            have.add(nm.lower())
            rename[q["name"]] = nm
            q["name"] = nm
        for q in new:
            if q.get("then_seq") in rename:
                q["then_seq"] = rename[q["then_seq"]]
            for st in all_steps(q["steps"]):
                for k in ("yes_seq", "no_seq"):
                    if st.get(k) in rename:
                        st[k] = rename[st[k]]
        data.setdefault("seqs", []).extend(new)
        write_project(tgt, data)
        self.info.config(text=f"✔ Copied {len(new)} sequence"
                              f"{'s' if len(new) != 1 else ''} into project "
                              f"\u201c{tgt}\u201d", fg="#059669")

    def get_from(self):
        """Copy sequences from another project into this one."""
        src = self._pick_project("Get from project", "Copy from which "
                                 "project?")
        if not src:
            return
        seqs = (read_project(src) or {}).get("seqs", [])
        if not seqs:
            self.info.config(text=f"✖ \u201c{src}\u201d has no sequences",
                             fg=RED)
            return
        what = ChoicePicker(self, "Get from project", f"Which from "
                            f"\u201c{src}\u201d?",
                            [f"All {len(seqs)} sequences"] +
                            [q["name"] for q in seqs]).run()
        if not what:
            return
        pick = (seqs if what.startswith("All ") and what not in
                [q["name"] for q in seqs]
                else [q for q in seqs if q["name"] == what])
        k = self._add_seqs(json.loads(json.dumps(pick)))
        self.info.config(text=f"✔ Copied {k} sequence{'s' if k != 1 else ''}"
                              f" from \u201c{src}\u201d", fg="#059669")

    def goto_projects(self):
        self.result = None
        self.destroy()
        self.app.root.after(100, self.app.open_projects)

    def copy_all(self):
        self.clipboard_clear()
        self.clipboard_append(json.dumps(self._all_data(),
                                         ensure_ascii=False))
        self.info.config(text=f"✔ Copied {len(self.app.seqs)} sequences - "
                              "paste them on another PC or in a message",
                         fg="#059669")

    def paste_all(self):
        try:
            k = self._add_seqs(json.loads(self.clipboard_get()))
            self.info.config(text=f"✔ Pasted {k} sequences", fg="#059669")
        except Exception as e:
            self.info.config(text=f"✖ Clipboard has no sequences ({e})",
                             fg=RED)

    def ok(self):
        i = self.sel()
        self.result = i if i is not None else self.app.cur
        self.destroy()


class ProjectsDialog(Dialog):
    """Each project is its own JSON file in the 'projects' folder."""

    def __init__(self, app):
        super().__init__(app.root, "Projects")
        self.app = app
        app._save_settings()
        self.label(self.body, "Each project is saved as its own file:",
                   bold=False, fg="#555").pack(anchor="w")
        self.label(self.body, PROJECTS_DIR, size=10, bold=False,
                   fg="#4f46e5").pack(anchor="w")
        fr = tk.Frame(self.body, bg=self.BG)
        fr.pack(fill="both", expand=True, pady=6)
        self.tv = ttk.Treeview(fr, columns=("name", "seqs", "changed"),
                               show="headings", height=7, selectmode="browse")
        for c, t, w, a in (("name", "Project", 230, "w"),
                           ("seqs", "Sequences", 90, "center"),
                           ("changed", "Last changed", 150, "center")):
            self.tv.heading(c, text=t)
            self.tv.column(c, width=sz(w), anchor=a)
        sb = ttk.Scrollbar(fr, orient="vertical", command=self.tv.yview)
        self.tv.configure(yscrollcommand=sb.set)
        self.tv.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.tv.bind("<Double-1>", lambda e: self.ok())
        g = tk.Frame(self.body, bg=self.BG)
        g.pack(fill="x")
        for i, (t, cmd) in enumerate((("➕ New", self.new),
                                      ("✏ Rename", self.rename),
                                      ("⧉ Copy", self.copy),
                                      ("🗑 Delete", self.delete),
                                      ("📥 Import file", self.import_file),
                                      ("💾 Export file", self.export_file),
                                      ("📂 Open folder", self.open_folder))):
            soft_button(g, t, cmd, size=11).grid(row=i // 4, column=i % 4,
                                                 sticky="ew", padx=3, pady=3)
        for c in range(4):
            g.columnconfigure(c, weight=1, uniform="b")
        self.info = self.label(self.body, "", size=10, bold=False,
                               fg="#059669")
        self.info.pack(anchor="w", pady=(4, 0))
        self.refresh(app.project)
        self.footer()
        self.foot.winfo_children()[0].config(text="✔  Open")

    def msg(self, text, ok=True):
        self.info.config(text=text, fg="#059669" if ok else RED)

    def sel(self):
        s = self.tv.selection()
        return s[0] if s else None

    def refresh(self, select=None):
        self.tv.delete(*self.tv.get_children())
        for name in list_projects():
            d = read_project(name)
            try:
                t = time.strftime("%d %b %Y %H:%M", time.localtime(
                    os.path.getmtime(project_path(name))))
            except OSError:
                t = ""
            self.tv.insert("", "end", iid=name, values=(
                ("▶ " if name == self.app.project else "") + name,
                len(d.get("seqs", [])), t))
        if select and self.tv.exists(select):
            self.tv.selection_set(select)
            self.tv.see(select)

    def unique(self, name):
        have = {n.lower() for n in list_projects()}
        name = safe_name(name)
        if name.lower() not in have:
            return name
        k = 2
        while f"{name} ({k})".lower() in have:
            k += 1
        return f"{name} ({k})"

    def new(self):
        name = NameDialog(self, "New project",
                          self.unique(f"Project {len(list_projects()) + 1}")
                          ).run()
        if name:
            name = self.unique(name)
            write_project(name, new_project_data())
            self.refresh(name)
            self.msg(f"✔ Made \u201c{name}\u201d - tap Open to use it")

    def rename(self):
        old = self.sel()
        if not old:
            return
        name = NameDialog(self, "Rename project", old).run()
        if not name or safe_name(name) == old:
            return
        name = self.unique(name)
        os.replace(project_path(old), project_path(name))
        for other in list_projects():           # keep "Open project" links
            d = read_project(other)
            hit = False
            for q in (d or {}).get("seqs", []):
                if q.get("then_project") == old:
                    q["then_project"], hit = name, True
            if hit:
                write_project(other, d)
        for q in self.app.seqs:
            if q.get("then_project") == old:
                q["then_project"] = name
        if old == self.app.project:
            self.app.project = name
            self.app._save_settings()
            self.app.proj_btn.config(text=f"📁  {name}  ▾")
        self.refresh(name)
        self.msg(f"✔ Renamed to \u201c{name}\u201d")

    def copy(self):
        src = self.sel()
        if not src:
            return
        name = self.unique(src + " copy")
        shutil.copyfile(project_path(src), project_path(name))
        self.refresh(name)
        self.msg(f"✔ Copied to \u201c{name}\u201d")

    def delete(self):
        name = self.sel()
        if not name:
            return
        if name == self.app.project:
            messagebox.showinfo("Delete", "This project is open. Open "
                                "another project first, then delete this one.",
                                parent=self)
            return
        if messagebox.askyesno("Delete", f"Delete project \u201c{name}\u201d?"
                               "\nIts file will be removed.", parent=self):
            os.remove(project_path(name))
            self.refresh(self.app.project)
            self.msg(f"✔ Deleted \u201c{name}\u201d")

    def import_file(self):
        path = filedialog.askopenfilename(
            parent=self, title="Import project",
            filetypes=[("KeyPresser project", "*.json"), ("All files", "*.*")])
        if not path:
            return
        try:
            with open(path, encoding="utf-8") as f:
                d = json.load(f)
            if not isinstance(d, dict) or not isinstance(d.get("seqs"), list):
                raise ValueError("not a KeyPresser project or sequences file")
            name = self.unique(os.path.splitext(os.path.basename(path))[0])
            write_project(name, d)
            self.refresh(name)
            self.msg(f"✔ Imported as \u201c{name}\u201d")
        except Exception as e:
            self.msg(f"✖ Could not import: {e}", ok=False)

    def export_file(self):
        name = self.sel()
        if not name:
            return
        path = filedialog.asksaveasfilename(
            parent=self, title="Export project", defaultextension=".json",
            initialfile=name + ".json",
            filetypes=[("KeyPresser project", "*.json")])
        if path:
            try:
                shutil.copyfile(project_path(name), path)
                self.msg(f"✔ Saved a copy to {os.path.basename(path)}")
            except Exception as e:
                self.msg(f"✖ Could not export: {e}", ok=False)

    def open_folder(self):
        try:
            os.makedirs(PROJECTS_DIR, exist_ok=True)
            os.startfile(PROJECTS_DIR)
        except Exception as e:
            self.msg(f"✖ {e}", ok=False)

    def ok(self):
        self.result = self.sel() or self.app.project
        self.destroy()


class RecordDoneDialog(Dialog):
    """After recording: add as one group or as separate steps."""

    def __init__(self, parent, steps):
        super().__init__(parent, "Recording finished")
        c = sum(s["type"] == "click" for s in steps)
        k = sum(s["type"] == "key" for s in steps)
        t = sum(s["type"] == "paste" for s in steps)
        self.label(self.body, f"Recorded {len(steps)} steps:  🖱 {c} clicks · "
                              f"⌨ {k} keys · ✍ {t} texts").pack(anchor="w")
        box = tk.Frame(self.body, bg="white", relief="flat", bd=0, highlightthickness=2, highlightbackground="#d5dcf2")
        box.pack(fill="x", pady=6)
        for i, st in enumerate(steps[:8], 1):
            tk.Label(box, text=f"{i}. {describe(st)}   ·  then "
                               f"{fmt(st['amin'])}s", bg="white", anchor="w",
                     font=(FONT, sz(10))).pack(fill="x", padx=6)
        if len(steps) > 8:
            tk.Label(box, text=f"… and {len(steps) - 8} more", bg="white",
                     anchor="w", font=(FONT, sz(10))).pack(fill="x", padx=6)
        self.how = tk.StringVar(value="As one 🗂 Group step")
        self.label(self.body, "Add them:").pack(anchor="w", pady=(6, 0))
        Choice(self.body, self.how, ["As one 🗂 Group step",
                                     "As separate steps"], cols=2
               ).pack(fill="x", pady=(2, 6))
        nr = tk.Frame(self.body, bg=self.BG)
        nr.pack(fill="x")
        self.label(nr, "Group name: ").pack(side="left")
        self.name = tk.StringVar(value=f"Recorded {time.strftime('%H:%M')}")
        tk.Entry(nr, textvariable=self.name, font=(FONT, sz(13)),
                 **FIELD).pack(side="left", fill="x",
                                            expand=True, ipady=sz(5))
        self.footer()
        self.foot.winfo_children()[0].config(text="✔  Add")
        self.foot.winfo_children()[1].config(text="Discard")

    def ok(self):
        self.result = ("group" if self.how.get().startswith("As one")
                       else "steps", self.name.get().strip() or "Recorded")
        self.destroy()


class KeyChooser(Dialog):
    def __init__(self, parent, current):
        super().__init__(parent, "Choose key")
        self.var = tk.StringVar(value=current if current in KEYS else "")
        self.any = tk.StringVar(value="" if current in KEYS else current)
        self.label(self.body, "Tap a key:").pack(anchor="w")
        Choice(self.body, self.var, list(KEYS), cols=3, size=12
               ).pack(fill="x", pady=4)
        self.label(self.body, "…or type ANY key / combo (j, shift+j, "
                              "ctrl+enter, F5):").pack(anchor="w",
                                                       pady=(8, 0))
        tk.Entry(self.body, textvariable=self.any, font=(FONT, sz(15)),
                 **FIELD).pack(fill="x", ipady=sz(5), pady=(2, 2))
        self.err = self.label(self.body, "", size=10, bold=False, fg=RED)
        self.err.pack(anchor="w")
        self.footer()

    def ok(self):
        a = self.any.get().strip()
        if a:
            try:
                parse_keys(a)
            except ValueError as e:
                self.err.config(text=f"✖ {e}")
                return
        self.result = a or self.var.get() or "Right Arrow (next)"
        self.destroy()


def describe(st):
    t = st.get("type")
    if t == "click":
        d = f"🖱 {st.get('button', 'Left')} click  ({st['x']}, {st['y']})"
    elif t == "key":
        d = f"⌨ {st.get('key')}"
    elif t == "link":
        d = f"🔗 {st.get('url')}"
        if st.get("browser"):
            d += f"  ({link_where(st)})"
    elif t == "ai":
        src = {"whole": "whole screen", "text": st.get("ai_text", "")}.get(
            st.get("ai_src"), "screen box")
        rm = st.get("ready_mode") if (st.get("ready") or
                                      st.get("ready_default")) else None
        n_ = len(st.get("ready") or [])
        how = {"only": f"💬 ready replies ({n_} rules) from {src}",
               "first": f"💬 ready replies ({n_}) or AI from {src}",
               "fallback": f"AI reply from {src} (💬 {n_} ready if it "
                           f"fails)"}.get(rm, f"AI reply from {src}")
        return (f"🤖 {how} → {{{st.get('save_as', 'reply')}}}"
                + ("" if rm == "only" else
                   f" (≥{st.get('min_words', 10)} words)")
                + f" → ✔ {action_text(st, True)} / ✖ "
                f"{action_text(st, False)}")
    elif t == "if":
        if st.get("op") == IF_CHANCE:
            return (f"🔀 If 🎲 {st.get('value', '50')}% chance  → ✔ "
                    f"{action_text(st, True)} / ✖ {action_text(st, False)}")
        return (f"🔀 If {st.get('var', '?')} {st.get('op', '=')} "
                f"{st.get('value', '')}  → ✔ {action_text(st, True)} / "
                f"✖ {action_text(st, False)}")
    elif t == "set":
        o, v, nm_ = st.get("op_set", "="), st.get("value", ""), st.get("var")
        d = {"+": f"🧮 {nm_} = {nm_} + {v}" if str(v) != "1"
             else f"🧮 {nm_}++",
             "-": f"🧮 {nm_} = {nm_} - {v}" if str(v) != "1"
             else f"🧮 {nm_}--",
             "formula": f"🧮 {nm_} = {v}"}.get(o, f"🧮 {nm_} = {v}")
        if st.get("keep"):
            d += "   (kept)"
        return d
    elif t == "count":
        nm = st.get("save_as", "count")
        how = (f"count \u201c{st.get('keyword', '')}\u201d" if st.get("by") != "read"
               else "read number")
        use = {"step": f" · run step {st.get('use_step', 1)} × "
                       f"{st.get('use_n') or nm}",
               "seq": f" · run \u201c{st.get('use_seq', '?')}\u201d × "
                      f"{st.get('use_n') or nm}"}.get(st.get("use"), "")
        chk = ("" if st.get("op", "any") == "any" else
               f" · if {nm} {st.get('op')} {fmt(st.get('num', 0))}")
        return (f"🔢 {nm} = {how}{use}{chk} → ✔ {action_text(st, True)} / "
                f"✖ {action_text(st, False)}")
    elif t == "find":
        ch_ = fnum(st.get("chance", 100), 100)
        return (f"🎯 Find & click"
                + (f" (🎲 {fmt(ch_)}%)" if ch_ < 100 else "")
                + f": {find_rule_text(st)} → "
                f"✔ {action_text(st, True)} / ✖ {action_text(st, False)}")
    elif t == "group":
        subs = st.get("steps", [])
        names = ", ".join(q.get("name") or describe(q)[:2].strip()
                          for q in subs[:4])
        d = (f"🗂 Group ({len(subs)} sub-step{'s' if len(subs) != 1 else ''})"
             + (f": {names}{'…' if len(subs) > 4 else ''}" if names else ""))
        if st.get("foreach"):
            d += f"  · 🔁 for each {st['foreach']}"
        if st.get("accounts"):
            d += f"  · 👥 for each of {len(st['accounts'])} accounts"
        ch_ = fnum(st.get("chance", 100), 100)
        if ch_ < 100:
            d += f"  · 🎲 runs {fmt(ch_)}% of the time"
    elif t == "paste":
        if st.get("source") == "ocr":
            d = (f"📋 Paste by reading ({st.get('x')}, {st.get('y')}): "
                 f"{len(st.get('pairs', []))} pair(s)")
        else:
            txt = st.get("text", "").replace("\n", " ⏎ ")
            d = f"📋 Paste \u201c{txt[:40]}{'…' if len(txt) > 40 else ''}\u201d"
        if st.get("click_first"):
            d += f"  ← click ({st.get('cx')}, {st.get('cy')}) first"
        if st.get("enter"):
            d += "  + Enter"
        return d
    elif t == "read":
        mm = st.get("mmode", "contains")
        rule = (f"{st.get('op', '=')} {fmt(st.get('num', 0))}"
                if mm == "number" else f"\u201c{st.get('pattern', '')}\u201d")

        return (f"🔍 Read ({st['x']}, {st['y']}) {mm} {rule} → "
                f"✔ {action_text(st, True)} / ✖ {action_text(st, False)}"
                + (f"  · 📥 {st['save_as']}" if st.get("save_as") else ""))
    else:
        return "⏱ Wait"
    n = int(st.get("times", 1))
    if t in ("click", "key", "group") and (n > 1 or st.get("times_expr")):
        d += (f"  × {st.get('times_expr') or n}  "
              f"(gap {span(st.get('tmin', 0), st.get('tmax', 0))}s)")
    return d


# ====================================================================
# the app
# ====================================================================
class App:
    BG = "#f4f6fd"

    def __init__(self, root, args):
        App.inst = self
        self.root, self.args = root, args
        self.q = queue.Queue()
        self.stop = threading.Event()
        self.pause = threading.Event()        # set = paused
        self.paused_total = 0.0
        self.pause_started = 0.0
        self.pause_btns = []
        self.live = {}
        self.mini_compact = False
        self.worker = None
        self.kbc = keyboard.Controller()
        self.msc = mouse.Controller()
        self.rjump, self.rset = None, []
        self.update_avail, self.update_err = None, ""
        self.updating, self.update_prog = False, 0.0
        self.webui, self.web_on, self.web_opened = None, False, 0
        self.web_last_poll, self.wstate = 0, {}
        self.web_jobs = {}
        self.t_started = time.time()
        self.rsnap = {}
        self.remote = None
        self.sending = False
        self.mini = None
        self.mini_rect = None
        self.logfile = open(args.log, "a", encoding="utf-8") if args.log else None

        s = self._load_settings()
        self.mini_compact = bool(s.get("mini_compact", False))
        if not hasattr(self, "ui_mode"):
            # classic window first, unless you picked the new one yourself
            self.ui_set = bool(s.get("ui_set"))
            self.ui_mode = s.get("ui", "classic") if self.ui_set else "classic"
            self.web_geom = s.get("web_geom", "")
            try:
                self.web_zoom = max(0.7, min(1.6, float(s.get("web_zoom",
                                                              0.9))))
            except (TypeError, ValueError):
                self.web_zoom = 0.9
        if s.get("gemini_key"):
            GEMINI["key"] = key_load(s.get("gemini_key"))
        if isinstance(s.get("remote"), dict) and not getattr(
                self, "_remote_loaded", False):
            rm = s["remote"]
            REMOTE.update(url=rm.get("url", ""),
                          token=key_load(rm.get("token", "")),
                          on=bool(rm.get("on")), keys=bool(rm.get("keys")),
                          steppics=rm.get("steppics", "off")
                          if rm.get("steppics") in ("off", "fail", "every")
                          else "off")
            self._remote_loaded = True
        APP_REF[:] = [self]
        self.win_geom = s.get("win_geom", "")
        self.win_zoomed = bool(s.get("win_zoomed", False))
        self._fitted = False
        DIALOG_SIZES.update(s.get("dlg_sizes") or {})
        global SCALE
        self.ui_size = s.get("ui_size", "Medium")
        if self.args.ui_size:
            self.ui_size = self.args.ui_size
        SCALE = SIZES.get(self.ui_size, SIZES["Medium"])
        self._style()
        self._build_ui(s)
        self._apply_cli()
        self._refresh_all()

        self.listener = keyboard.Listener(on_press=self._on_key)
        self.listener.daemon = True
        self.listener.start()
        root.protocol("WM_DELETE_WINDOW", self.close_button)
        root.after(50, self.poll)
        root.after(150, self._track_mouse)
        root.after(200, self._live_tick)
        if args.start:
            root.after(400, self.start)
        if args.open_picker:
            root.after(800, self.pick_point)
        if args.pause_at:
            root.after(int(args.pause_at * 1000), self.toggle_pause)
            root.after(int((args.pause_at + args.pause_for) * 1000),
                       self.toggle_pause)
        if args.zoom:
            root.after(1200, self.toggle_zoom)
        if args.log_geometry:
            def _lg():
                g = self.grip
                self.log(f"geom {self.root.geometry()} grip "
                         f"{g.winfo_rootx() + g.winfo_width() // 2} "
                         f"{g.winfo_rooty() + g.winfo_height() // 2}")
            root.after(2500, _lg)
        if args.list_profiles:
            for br in BROWSERS:
                self.log(f"exe {br} {browser_exe(br)}")
                for d, nm in browser_profiles(br):
                    self.log(f"profile {br} [{d}] {nm}")
            root.after(800, self.close)
        if args.record_test:
            root.after(600, self.start_recording)
        if args.draw_box_test:
            def _box_done(box):
                self.log(f"box {' '.join(str(int(v)) for v in box)}"
                         if box else "box none")
                self.root.after(100, self.close)
            root.after(800, lambda: draw_box_on_screen(
                self.root, _box_done, hide=(self.root,)))
        if args.show_keyboard:
            root.after(1500, open_touch_keyboard)
        if args.open_projects:
            root.after(800, self.open_projects)
        if args.quit_soon:
            root.after(int(args.quit_soon * 1000), self.close)
        if args.open_seq_list:
            root.after(800, self.open_seq_list)
        if args.open_step_editor is not None:
            root.after(800, lambda: self.edit_step(args.open_step_editor))
        if args.remote_url:
            REMOTE.update(url=args.remote_url, token=args.remote_token,
                          on=True, keys=bool(args.remote_allow_keys))
        self.remote = RemoteClient(self)
        root.after(300, self._remote_tick)
        root.after(250, self._web_tick)
        root.after(8000, self._update_tick)
        self.bg_close = bool(s.get("bg_close", False))
        self.sched = None                     # ⏰ {"at", "awake", "quiet"}
        sc = s.get("sched") or {}
        if isinstance(sc, dict) and fnum(sc.get("at"), 0) > time.time() + 5:
            root.after(1500, lambda: self.start_later(
                fnum(sc["at"]), sc.get("awake", True), sc.get("quiet")))
        root.after(1000, self._sched_tick)
        if getattr(args, "single", False):
            threading.Thread(target=self._instance_server,
                             daemon=True).start()
        if getattr(args, "background", False):
            root.withdraw()                 # started with Windows: hidden
        if os.environ.get("KP_STARTED_FILE"):          # used by the tests
            try:
                with open(os.environ["KP_STARTED_FILE"], "a") as f:
                    f.write(f"{os.getpid()} {APP_VERSION} "
                            f"{os.path.getmtime(sys.executable):.0f}\n")
            except Exception:
                pass
        if args.self_update:
            root.after(1500, self.do_update)
        want_web = args.webui or (self.ui_mode == "web" and not
                                  args.no_settings and not args.classic
                                  and not os.environ.get("KP_CLASSIC")
                                  and not getattr(args, "background", False))
        if want_web:
            root.after(400, lambda: self.open_web(quiet=True))
        if args.gemini_base:
            GEMINI["base"] = args.gemini_base
        if args.gemini_key:
            GEMINI["key"] = args.gemini_key
        if args.dialog_zoom:
            DIALOG_TEST["zoom"] = True
        if args.dialog_scroll is not None:
            DIALOG_TEST["scroll"] = args.dialog_scroll
        if args.open_script:
            def _os():
                self.open_script()
            root.after(1500, _os)
        if args.open_vars:
            root.after(1500, self.open_vars)
        if args.open_gmail:
            def _og():
                for w in root.winfo_children():
                    if hasattr(w, "_gmail_open"):
                        w._gmail_open()
                        return
                root.after(500, _og)
            root.after(1800, _og)

    # ---------------------------------------------------------- settings
    def _load_settings(self):
        s = {}
        self.project = "Test"
        if not self.args.no_settings:
            try:
                with open(SETTINGS_FILE, encoding="utf-8") as f:
                    s = json.load(f)
            except Exception:
                s = {}
            try:
                os.makedirs(PROJECTS_DIR, exist_ok=True)
                names = list_projects()
                want = (self.args.project or s.get("project")
                        or (names[0] if names else "My project"))
                found = next((n for n in names
                              if n.lower() == safe_name(want).lower()), None)
                if found is None:
                    # first project ever: bring in the old settings
                    data = ({k: s[k] for k in PROJECT_KEYS if k in s}
                            if not names else {})
                    write_project(want, data or new_project_data())
                    found = safe_name(want)
                self.project = found
                pdata = read_project(found)
                for k in PROJECT_KEYS:
                    s.pop(k, None)
                s.update({k: v for k, v in pdata.items() if k in PROJECT_KEYS})
            except Exception:
                pass
        return self._take_project(s)

    def _take_project(self, s):
        """Load sequences / points / links from settings dict s."""
        self.points = s.get("points", [])
        self.links = s.get("links", [])
        self.pvars = dict(s.get("pvars") or {})
        if "gvars" in s or not hasattr(self, "gvars"):
            self.gvars = dict(s.get("gvars") or {})
        APP_VARS.clear()
        APP_VARS.update(self.gvars)
        APP_VARS.update(self.pvars)
        seqs = s.get("seqs")
        if not seqs:                       # older settings: one sequence
            seqs = [{"name": "Sequence 1", "loops": str(s.get("loops", "0")),
                     "steps": s.get("steps", [])}]
        self.seqs = seqs
        self.cur = min(max(0, int(fnum(s.get("cur", 0)))), len(seqs) - 1)
        self.steps = self.seqs[self.cur]["steps"]
        return s

    def _state(self):
        return {"key_on": self.key_on.get(), "key": self.key.get(),
                "kmin": self.kmin.get(), "kmax": self.kmax.get(),
                "limit": self.limit.get(), "delay": self.delay.get(),
                "pmin": self.pmin.get(), "pmax": self.pmax.get(),
                "restore": self.restore.get(), "points": self.points,
                "points_on": self.points_on.get(),
                "links_on": self.links_on.get(), "links": self.links,
                "seqs": self._sync_loops(), "cur": self.cur,
                "hide": self.hide.get(), "ui_size": self.ui_size,
                "mini_compact": self.mini_compact,
                "ui": getattr(self, "ui_mode", "web"),
                "web_geom": getattr(self, "web_geom", ""),
                "ui_set": getattr(self, "ui_set", False),
                "bg_close": getattr(self, "bg_close", False),
                "on_top": getattr(self, "on_top", False),
                "sched": getattr(self, "sched", None),
                "web_zoom": getattr(self, "web_zoom", 0.9),
                "gemini_key": key_save(GEMINI["key"]),
                "remote": {"url": REMOTE["url"],
                           "token": key_save(REMOTE["token"]),
                           "on": REMOTE["on"], "keys": REMOTE["keys"],
                           "steppics": REMOTE.get("steppics", "off")},
                "win_geom": self._normal_geom(),
                "win_zoomed": self._is_zoomed(), "dlg_sizes": DIALOG_SIZES,
                "pvars": self.pvars, "gvars": self.gvars}

    def _save_settings(self):
        if self.args.no_settings:
            return
        data = self._state()
        app = {k: v for k, v in data.items() if k not in PROJECT_KEYS}
        app["project"] = self.project
        try:
            with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
                json.dump(app, f, indent=1)
        except Exception:
            pass
        try:
            write_project(self.project, data)
        except Exception as e:
            try:
                self.status.set(f"Could not save project: {e}")
            except Exception:
                pass

    # ---------------------------------------------------------- projects
    def _rebuild(self, s, tab=None):
        for w in self.root.winfo_children():
            w.destroy()
        self._style()
        self._build_ui(s)
        self._refresh_all()
        if tab is not None:
            self.nb.select(tab)

    def switch_project(self, name, force=False):
        if self.running() or (self.args.no_settings and not force):
            return
        self._save_settings()
        pdata = read_project(name) or new_project_data()
        s = self._state()
        for k in PROJECT_KEYS:
            s.pop(k, None)
        s.update({k: v for k, v in pdata.items() if k in PROJECT_KEYS})
        self.project = name
        tab = self.nb.index("current")
        self._take_project(s)
        self._rebuild(s, tab)
        self._save_settings()
        self.status.set(f"Opened project \u201c{name}\u201d")

    # ---------------------------------------------------------- 🌐 new window
    def _wsnapshot(self):
        run = self.running()
        lv = self.live if (self.live and run) else {}
        cd = lv.get("cd")
        cdo = None
        if run and cd:
            try:
                left = max(0.0, cd[0] - self.vnow())
                cdo = {"left": left, "total": float(cd[1]), "what": cd[2]}
            except Exception:
                cdo = None
        rd = lv.get("read") or {}
        q = self.seqs[self.cur] if self.seqs else {"steps": []}
        steps = []
        for st in q.get("steps", []):
            a_, b_ = fnum(st.get("amin", 0)), fnum(st.get("amax", 0))
            try:
                d_ = describe(st)
            except Exception:
                d_ = st.get("type", "?")
            ch = fnum(st.get("chance", 100), 100)
            steps.append({"name": st.get("name", ""), "desc": d_,
                          "wait": (f"{fmt(a_)}-{fmt(b_)} s" if a_ != b_ else
                                   f"{fmt(a_)} s") if (a_ or b_) else "",
                          "once": st.get("run") == "once",
                          "chance": fmt(ch) if ch < 100 else ""})
        if time.time() - getattr(self, "_plist_t", 0) > 5:
            self._plist, self._plist_t = list_projects(), time.time()
        projs = list(self._plist)
        if self.project not in projs:
            projs.append(self.project)
        vs = lv.get("vars") if run else None
        if vs is None:
            vs = dict(APP_VARS)
        r = self.remote
        self._wrev = getattr(self, "_wrev", 0) + (1 if getattr(
            self, "_hl_last", None) != getattr(self, "_hl", None) else 0)
        self._hl_last = getattr(self, "_hl", None)
        return {"project": self.project, "projects": projs,
                "seqs": [{"name": x["name"], "n": len(x["steps"])}
                         for x in self.seqs],
                "cur": self.cur, "steps": steps,
                "loops": str(q.get("loops", "0")),
                "then": q.get("then", "stop") or "stop",
                "then_seq": q.get("then_seq", ""),
                "then_project": q.get("then_project", ""),
                "delay": self.delay.get() if hasattr(self, "delay") else "3",
                "running": run, "paused": run and self.pause.is_set(),
                "now": getattr(self, "_hl", -1) if run else -1,
                "rev": self._wrev, "status": self.status.get(),
                "counts": self.count_var.get() if hasattr(
                    self, "count_var") else "",
                "live": {"step": lv.get("step", ""), "desc": lv.get("desc", ""),
                         "cd": cdo, "read": {"text": str(rd.get("text", ""))[:240],
                                             "ok": bool(rd.get("ok")),
                                             "action": rd.get("action", "")}
                         if rd else None},
                "vars": {k: (v[:120] if isinstance(v, str) else fmt(v))
                         for k, v in list(vs.items())[:40]},
                "remote": {"on": REMOTE["on"],
                           "connected": bool(r and r.connected),
                           "live": bool(r and r.live)},
                "version": APP_VERSION,
                "zoom": getattr(self, "web_zoom", 0.9),
                "bg_close": getattr(self, "bg_close", False),
                "sched": self._sched_snap(),
                "autostart": self._autostart_cached(),
                "update": ({"build": self.update_avail.get("build"),
                            "notes": self.update_avail.get("notes", "")}
                           if self.update_avail else None),
                "updating": self.update_prog if self.updating else None,
                "mode": self.mode() if hasattr(self, "nb") else "sequence",
                "timers": {"key_on": self.key_on.get(), "key": self.key.get(),
                           "kmin": self.kmin.get(), "kmax": self.kmax.get(),
                           "limit": self.limit.get(),
                           "points_on": self.points_on.get(),
                           "restore": self.restore.get(),
                           "points": self.points,
                           "links_on": self.links_on.get(),
                           "links": self.links, "hide": self.hide.get()}}

    def _web_tick(self):
        try:
            self.wstate = self._wsnapshot()
        except Exception as e:
            self.wstate = dict(getattr(self, "wstate", {}) or {},
                               status=f"✖ {e}")
        w = self.webui
        if w and self.web_on and w.proc is not None:
            if not w.window_alive() and time.time() - self.web_opened > 8:
                if w.closed_at and time.time() - w.closed_at < 2.5:
                    pass                     # maybe a reload - wait a bit
                elif self.root.state() == "withdrawn":
                    if self.bg_close:        # keep running in the back
                        self.web_on = False
                        self._bg_note()
                    else:
                        self.close()         # the window was closed
                        return
        self.root.after(200, self._web_tick)

    def web_get(self, path, q):
        if path == "/api/step":
            i = int(fnum(q.get("i"), -1))
            if 0 <= i < len(self.steps):
                return {"step": self.steps[i]}
            return {}
        if path == "/api/job":
            return self.web_jobs.get(q.get("id", ""), {"done": False})
        if path == "/api/vars":
            return {"g": dict(self.gvars), "p": dict(self.pvars)}
        if path == "/api/projects":
            out = []
            for nm in list_projects():
                d = read_project(nm) or {}
                sq = d.get("seqs") or []
                out.append({"name": nm, "seqs": len(sq),
                            "steps": sum(len(x.get("steps", [])) for x in sq)})
            return {"projects": out, "current": self.project}
        if path == "/api/script":
            self._sync_loops()
            what = q.get("what", "seq")
            if what == "seq":
                d = json.loads(json.dumps(self.seqs[self.cur]))
                lines = script_seq_lines(d, self.cur + 1)
            else:
                d = {"vars": dict(self.pvars),
                     "seqs": json.loads(json.dumps(self.seqs))}
                lines = []
                if d["vars"]:
                    lines += ["🏷 Variables: " + ",  ".join(
                        f"{k} = {v}" for k, v in d["vars"].items()), ""]
                for k, x in enumerate(d["seqs"], 1):
                    lines += script_seq_lines(x, k)
            return {"json": json.dumps(d, indent=2, ensure_ascii=False),
                    "text": "\n".join(lines)}
        if path == "/api/remote":
            r = self.remote
            return {"url": REMOTE["url"], "token": REMOTE["token"],
                    "on": REMOTE["on"], "keys": REMOTE["keys"],
                    "connected": bool(r and r.connected),
                    "err": (r.err if r else "")}
        profs = {}
        for b in ("Chrome", "Edge"):
            try:
                profs[b] = [[d, n_] for d, n_ in browser_profiles(b)]
            except Exception:
                profs[b] = []
        return {"keys": list(KEYS), "actions": ACTIONS, "if_ops": IF_OPS,
                "vars": sorted(set(APP_VARS) | {"loop", "rep", "index"},
                               key=str.lower),
                "seqs": [x["name"] for x in self.seqs],
                "projects": list_projects(), "profiles": profs,
                "gemini": bool(GEMINI["key"]),
                "ai_prompt": AI_DEFAULT_PROMPT, "ai_model": AI_DEFAULT_MODEL}

    def _unique_project(self, name):
        have = {x.lower() for x in list_projects()}
        name = safe_name(name)
        if name.lower() not in have:
            return name
        k = 2
        while f"{name} ({k})".lower() in have:
            k += 1
        return f"{name} ({k})"

    def web_project(self, n, c):
        if self.running():
            return False, "Stop first"
        name = safe_name(str(c.get("name", "")).strip())
        if n == "project_new":
            name = self._unique_project(name or "Project")
            write_project(name, new_project_data())
            return True, {"msg": f"✔ Made \u201c{name}\u201d", "name": name}
        if name not in list_projects():
            return False, "✖ project not found"
        if n == "project_open":
            self.switch_project(name, force=self.args.no_settings)
            return True, f"📁 {name}"
        if n == "project_copy":
            new = self._unique_project(name + " copy")
            shutil.copyfile(project_path(name), project_path(new))
            return True, {"msg": f"✔ Copied to \u201c{new}\u201d", "name": new}
        if n == "project_delete":
            if name == self.project:
                return False, "✖ This project is open - open another first"
            os.remove(project_path(name))
            return True, f"Deleted \u201c{name}\u201d"
        if n == "project_rename":
            new = safe_name(str(c.get("new", "")).strip())
            if not new or new == name:
                return False, ""
            new = self._unique_project(new)
            os.replace(project_path(name), project_path(new))
            for other in list_projects():
                d = read_project(other)
                hit = False
                for q in (d or {}).get("seqs", []):
                    if q.get("then_project") == name:
                        q["then_project"], hit = new, True
                if hit:
                    write_project(other, d)
            for q in self.seqs:
                if q.get("then_project") == name:
                    q["then_project"] = new
            if name == self.project:
                self.project = new
                try:
                    self.proj_btn.config(text=f"📁  {new}  ▾")
                except Exception:
                    pass
                self._save_settings()
            return True, {"msg": f"✔ Renamed to \u201c{new}\u201d", "name": new}
        return False, "unknown"

    def _web_min(self, on):
        """Minimize / bring back the new window (for picking on screen)."""
        try:
            u = ctypes.windll.user32
            for h in web_windows():
                if on:
                    u.ShowWindow(h, 6)               # SW_MINIMIZE
                else:
                    u.ShowWindow(h, 9)               # SW_RESTORE
                    u.SetForegroundWindow(h)
        except Exception:
            pass

    def web_job(self, c):
        """Things that need the screen (pick, draw box …) - finish later,
        the page asks /api/job?id=… for the result."""
        import secrets as _sec
        jid = _sec.token_hex(6)
        self.web_jobs[jid] = {"done": False}
        kind = c.get("kind")

        def finish(**res):
            self.web_jobs[jid] = dict(res, done=True)
            self._web_min(False)

        if kind == "pick":
            self._web_min(True)
            self.root.after(350, lambda: pick_on_screen(
                self.root, lambda x, y: finish(x=x, y=y)))
        elif kind == "box":
            self._web_min(True)

            def got(box):
                if box:
                    l_, t_, r_, b_ = box
                    finish(x=int((l_ + r_) / 2), y=int((t_ + b_) / 2),
                           aw=int(r_ - l_), ah=int(b_ - t_))
                else:
                    finish()
            self.root.after(350, lambda: draw_box_on_screen(self.root, got))
        elif kind == "cut":
            # ✂ drag a box round an icon / button: its picture for Find
            self._web_min(True)

            def got_cut(box):
                if not box:
                    return finish()

                def grab():
                    try:
                        l_, t_, r_, b_ = [int(v) for v in box]
                        img, w_, h_ = cut_picture(l_, t_, r_, b_)
                        finish(img=img, w=w_, h=h_, x=int((l_ + r_) / 2),
                               y=int((t_ + b_) / 2))
                    except Exception as e:
                        finish(error=str(e))
                self.root.after(250, grab)     # let the dim screen go first
            self.root.after(350, lambda: draw_box_on_screen(self.root,
                                                            got_cut))
        elif kind == "show":
            x, y = fnum(c.get("x")), fnum(c.get("y"))
            w, h = fnum(c.get("aw"), 300), fnum(c.get("ah"), 60)
            self._web_min(True)
            self.root.after(300, lambda: show_box_overlay(
                self.root, (x - w / 2, y - h / 2, x + w / 2, y + h / 2), 2.5))
            self.root.after(3000, lambda: finish())
        elif kind == "gmail":
            def g():
                r_ = GmailDialog(self.root, str(c.get("url", ""))).run()
                finish(url=r_ or "")
            self.root.after(10, g)
        elif kind == "gemini_key":
            def g():
                r_ = GeminiKeyDialog(self.root).run()
                if r_ is not None:
                    GEMINI["key"] = r_
                    self._save_settings()
                finish(gemini=bool(GEMINI["key"]))
            self.root.after(10, g)
        elif kind == "remote_test":
            old = dict(REMOTE)
            snap = dict(self.rsnap)

            def g():
                try:
                    REMOTE.update(url=str(c.get("url", "")).strip(),
                                  token=str(c.get("token", "")).strip())
                    _rhttp("POST", "/api/hb", snap, timeout=10)
                    finish(ok=True, msg="✔ The server answered - it works")
                except Exception as e:
                    finish(ok=False, msg=f"✖ {e}")
                finally:
                    REMOTE.update({k: old[k] for k in ("url", "token")})
            threading.Thread(target=g, daemon=True).start()
        elif kind == "gemini_check":
            def g():
                try:
                    n_ = len(gemini_models(str(c.get("key", "")).strip()))
                    finish(ok=True, msg=f"✔ Key works ({n_} models)")
                except Exception as e:
                    finish(ok=False, msg=f"✖ {e}")
            threading.Thread(target=g, daemon=True).start()
        elif kind == "models":
            def g():
                try:
                    finish(models=gemini_models())
                except Exception as e:
                    finish(error=str(e))
            threading.Thread(target=g, daemon=True).start()
        else:
            finish(error="unknown")
        return True, {"job": jid}

    def _select(self, i):
        if 0 <= i < len(self.steps):
            self.stree.selection_set(str(i))

    def web_exec(self, c):
        """A button in the new window (runs on the main thread)."""
        n = c.get("cmd")
        run = self.running()
        later = lambda fn: (self.root.after(10, fn), (True, ""))[1]
        busy = (False, "Stop first")
        i = int(fnum(c.get("i", -1), -1))
        if n in ("start", "stop", "pause"):
            if n == "start" and not run:
                self.start()
            elif n == "stop" and run:
                self.stop.set()
            elif n == "pause" and run:
                self.toggle_pause()
            return True, ""
        if n == "select_seq":
            if run:
                return busy
            if 0 <= i < len(self.seqs) and i != self.cur:
                self.switch_seq(i)
            return True, ""
        if n == "switch_project":
            if run:
                return busy
            self.switch_project(str(c.get("name", "")),
                                force=self.args.no_settings)
            return True, ""
        if n in ("add_step", "edit_step", "copy_step", "test_step"):
            if run:
                return busy
            if n == "add_step":
                a_ = int(fnum(c.get("after", -1), -1))
                if a_ >= 0:
                    self._select(a_)
                else:
                    self.stree.selection_remove(self.stree.selection())
                return later(self.add_step)
            self._select(i)
            return later({"edit_step": lambda: self.edit_step(i),
                          "copy_step": self.copy_step,
                          "test_step": self.test_step}[n])
        if n == "job":
            return self.web_job(c)
        if n == "set_vars":
            g_, p_ = c.get("g") or {}, c.get("p") or {}
            for d_ in (g_, p_):
                for k_ in d_:
                    if not VAR_RE.match(k_):
                        return False, f"✖ bad name \u201c{k_}\u201d"
            self.gvars = {k_: str(v) for k_, v in g_.items()}
            self.pvars = {k_: str(v) for k_, v in p_.items()}
            APP_VARS.clear()
            APP_VARS.update(self.gvars)
            APP_VARS.update(self.pvars)
            self._save_settings()
            return True, "✔ Variables saved"
        if n.startswith("project_"):
            return self.web_project(n, c)
        if n == "script_apply":
            if run:
                return busy
            what = "seq" if c.get("what") == "seq" else "project"
            try:
                d = parse_script(what, str(c.get("text", "")))
            except ValueError as e:
                return False, f"✖ {e}"
            self.apply_script("This sequence" if what == "seq" else
                              "Whole project", d)
            return True, "✔ Steps updated"
        if n == "remote_save":
            REMOTE.update(url=str(c.get("url", "")).strip(),
                          token=str(c.get("token", "")).strip(),
                          on=bool(c.get("on")), keys=bool(c.get("keys")))
            self._save_settings()
            if self.remote:
                self.remote.wake.set()
            return True, "✔ Saved"
        if n == "gemini_save":
            GEMINI["key"] = str(c.get("key", "")).strip()
            self._save_settings()
            return True, "✔ Gemini key saved" if GEMINI["key"] else \
                "Gemini key removed"
        if n == "set_mode":
            if run:
                return busy
            self.args.mode = None             # the tab decides from now on
            if hasattr(self, "nb"):
                self.nb.select(0 if c.get("mode") == "sequence" else 1)
            return True, ""
        if n == "set_timer":
            f_, v_ = c.get("field"), c.get("value")
            vars_ = {"key_on": self.key_on, "key": self.key,
                     "kmin": self.kmin, "kmax": self.kmax,
                     "limit": self.limit, "points_on": self.points_on,
                     "restore": self.restore, "links_on": self.links_on,
                     "hide": self.hide}
            if f_ not in vars_:
                return False, "unknown"
            if f_ == "key":
                try:
                    parse_keys(str(v_))
                except ValueError as e:
                    return False, f"✖ {e}"
            if isinstance(vars_[f_], tk.BooleanVar):
                vars_[f_].set(bool(v_))
            else:
                vars_[f_].set(str(v_))
            self._save_settings()
            return True, ""
        if n in ("point_save", "point_del", "link_save", "link_del"):
            if run:
                return busy
            lst = self.points if n.startswith("point") else self.links
            if n.endswith("_del"):
                if 0 <= i < len(lst):
                    del lst[i]
            else:
                it = c.get("item") or {}
                a_, b_ = sorted((max(0.0, fnum(it.get("min"), 10)),
                                 max(0.0, fnum(it.get("max"), 20))))
                if n == "point_save":
                    it = {"x": int(fnum(it.get("x"))), "y": int(fnum(it.get("y"))),
                          "min": a_, "max": max(b_, 0.1),
                          "click": it.get("click", "Left")}
                else:
                    url = fix_url(str(it.get("url", "")))
                    if not url:
                        return False, "✖ please enter a link"
                    loop = it.get("mode") == "loop"
                    if loop and b_ <= 0:
                        return False, "✖ repeat time must be more than 0"
                    it = {"url": url, "mode": "loop" if loop else "once",
                          "min": a_, "max": b_,
                          "browser": it.get("browser", ""),
                          "profile_dir": it.get("profile_dir", ""),
                          "profile_name": it.get("profile_name", ""),
                          "maximize": bool(it.get("maximize", True)),
                          "new_window": bool(it.get("new_window")),
                          "private": bool(it.get("private"))}
                if 0 <= i < len(lst):
                    lst[i] = it
                else:
                    lst.append(it)
            try:
                self._refresh_points()
                self._refresh_links()
            except Exception:
                pass
            self._save_settings()
            return True, "✔ Saved" if n.endswith("save") else "Deleted"
        if n == "save_step":
            if run:
                return busy
            try:
                st = validate_step(c.get("step"))
            except ValueError as e:
                return False, f"✖ {e}"
            if 0 <= i < len(self.steps):
                self.steps[i] = st
                pos = i
            else:
                a_ = int(fnum(c.get("after", -1), -1))
                pos = len(self.steps) if a_ < 0 else min(len(self.steps),
                                                          a_ + 1)
                self.steps.insert(pos, st)
            self._refresh_steps(select=pos)
            self._save_settings()
            return True, {"msg": "✔ Saved", "i": pos}
        if n == "check_step":
            try:
                return True, {"step": validate_step(c.get("step"))}
            except ValueError as e:
                return False, f"✖ {e}"
        if n == "test_step_data":
            if run:
                return busy
            try:
                st = validate_step(c.get("step"))
            except ValueError as e:
                return False, f"✖ {e}"
            if st.get("type") != "wait":
                st["amin"] = st["amax"] = 0
            self._launch(lambda: self.work_sequence(
                {"steps": [st], "loops": 1, "delay": 1}, test=True))
            return True, "▶ Testing this step…"
        if n == "delete_step":
            if run:
                return busy
            if 0 <= i < len(self.steps):
                del self.steps[i]
                self._refresh_steps(select=min(i, len(self.steps) - 1))
                self._save_settings()
                return True, f"Step {i + 1} deleted"
            return False, ""
        if n == "move_step":
            if run:
                return busy
            a_, b_ = int(fnum(c.get("from"), -1)), int(fnum(c.get("to"), -1))
            if 0 <= a_ < len(self.steps) and 0 <= b_ < len(self.steps):
                st = self.steps.pop(a_)
                self.steps.insert(b_, st)
                self._refresh_steps(select=b_)
                self._save_settings()
                return True, f"Moved to step {b_ + 1}"
            return False, ""
        if n == "set_loops":
            self.loops.set(str(max(0, int(fnum(c.get("value"), 0)))))
            self._sync_loops()
            self._save_settings()
            return True, ""
        if n == "set_delay":
            self.delay.set(str(max(0, int(fnum(c.get("value"), 3)))))
            self._save_settings()
            return True, ""
        if n == "set_then":
            t = c.get("then", "stop")
            if "then_seq" in c:
                self.then_seq.set(str(c["then_seq"]))
            if "then_project" in c:
                self.then_proj.set(str(c["then_project"]))
            if t == "goto" and not self.then_seq.get() and self.seqs:
                self.then_seq.set(self.seqs[0]["name"])
            self.then_var.set({"next": "Next sequence",
                               "goto": "Go to sequence",
                               "project": "Open project"}.get(t, "Stop"))
            self._save_settings()
            return True, ""
        dialogs = {"projects": self.open_projects, "vars": self.open_vars,
                   "script": self.open_script, "connect": self.open_connect,
                   "new_seq": self.new_seq, "seq_list": self.open_seq_list,
                   "record": self.start_recording}
        if n in dialogs:
            if run and n != "connect":
                return busy
            return later(dialogs[n])
        if n == "keyboard":
            open_touch_keyboard()
            return True, ""
        if n == "check_update":
            self.check_update(quiet=False)
            return True, f"Checking… (this is {APP_VERSION})"
        if n == "update_now":
            return self.do_update()
        if n == "classic":
            self.use_classic()
            self.root.lift()
            return True, "Classic window opened"
        if n == "autostart":
            return self.set_autostart(bool(c.get("on")))
        if n == "start_later":
            try:
                return self.start_later(parse_later(c), c.get("awake", True))
            except ValueError as e:
                return False, str(e)
        if n == "cancel_later":
            return self.cancel_later()
        if n == "bg_close":
            self.bg_close = bool(c.get("on"))
            self._save_settings()
            return True, ("🌙 Closing the window keeps KeyPresser running"
                          if self.bg_close else "Closing the window quits")
        if n == "quit":
            self.root.after(200, self.close)
            return True, "Bye"
        if n == "web_zoom":
            try:
                self.web_zoom = max(0.7, min(1.6, float(c.get("value", 0.9))))
            except (TypeError, ValueError):
                return False, "bad size"
            self._save_settings()
            return True, f"Text size {round(self.web_zoom * 100)}%"
        return False, "unknown"

    def open_web(self, quiet=False):
        if not quiet:
            self.ui_set = True          # you picked the new window yourself
        if self.webui is None:
            self.webui = WebUI(self)
            self.log(f"webui {self.webui.url}")
        if not self.webui.html:
            if not quiet:
                self.status.set("✖ new window files are missing")
            return False
        if not self.webui.open_window():
            if not quiet:
                messagebox.showinfo("New window", "Microsoft Edge or Chrome "
                                    "is needed for the new window.",
                                    parent=self.root)
            return False
        self.web_on, self.web_opened = True, time.time()
        self.ui_mode = "web"
        self.root.withdraw()
        self._save_settings()
        return True

    def _main_visible(self):
        try:
            return self.root.state() not in ("withdrawn", "iconic")
        except Exception:
            return True

    def _show_main(self):
        """Show the main window again - the new one if it's in use."""
        if self.web_on and self.webui and self.webui.window_alive():
            return
        self.root.deiconify()

    def use_classic(self):
        self.ui_mode, self.ui_set = "classic", True
        self.web_on = False
        if self.webui:
            self.webui.close_window()
        self.root.deiconify()
        self._save_settings()

    # ---------------------------------------------------------- ☁ remote
    def open_connect(self):
        r = ConnectDialog(self).run()
        if r:
            REMOTE.update(r)
            self._save_settings()
            if self.remote:
                self.remote.wake.set()

    def _rsnapshot(self):
        lv = self.live if (self.live and self.running()) else {}
        rd = lv.get("read") or {}
        st = self.status.get()
        run = self.running()
        state = ("paused" if run and self.pause.is_set() else
                 "running" if run else "stopped")
        if time.time() - getattr(self, "_plist_t", 0) > 10:
            self._plist, self._plist_t = list_projects(), time.time()
        vs = lv.get("vars") if run else None
        if vs is None:
            vs = dict(APP_VARS)
        return {"version": APP_VERSION,
                "pc": os.environ.get("COMPUTERNAME", ""), "state": state,
                "project": self.project,
                "sequence": (self.seqs[self.cur]["name"] if self.seqs and
                             0 <= self.cur < len(self.seqs) else ""),
                "step": lv.get("step", "") if run else "", "status": st,
                "read": str(rd.get("text", ""))[:300],
                "ai": self._ai_snap(),
                "sched": self._sched_snap(),
                "error": st if st.startswith("✖") else "",
                "vars": {k: (v[:200] if isinstance(v, str) else fmt(v))
                         for k, v in list(vs.items())[:60]},
                "counts": dict(lv.get("counts") or {}),
                "projects": self._plist, "keys_allowed": REMOTE["keys"],
                "steppics": REMOTE.get("steppics", "off"),
                "started": self.t_started,
                "live": bool(self.remote and self.remote.live),
                "stream": dict({k: round(v, 1) for k, v in
                                STREAM_STATS.items()}, way=_fast_method()),
                "update": (self.update_avail or {}).get("build")}

    def _remote_tick(self):
        try:
            self.rsnap = self._rsnapshot()
            r = self.remote
            if r and r.live:
                self.cloud_btn.config(text="⚡ LIVE", bg=RED,
                                      activebackground=RED)
                if not self.root.title().startswith("⚡"):
                    self.root.title("⚡ LIVE - remote view on · " +
                                    self.root.title())
            else:
                ok = r and r.connected
                self.cloud_btn.config(
                    text="☁ ✔" if ok else ("☁ ✖" if REMOTE["on"] else "☁"),
                    bg="#059669" if ok else "#4338ca",
                    activebackground="#10b981" if ok else "#6366f1")
                if self.root.title().startswith("⚡"):
                    self.root.title(self.root.title().split(" · ", 1)[-1])
        except Exception:
            pass
        self.root.after(700, self._remote_tick)

    def _after_stop(self, fn):
        self.stop.set()

        def later():
            if self.running():
                self.root.after(150, later)
            else:
                fn()
        later()

    # ---------------------------------------------------------- ⬆ updates
    def check_update(self, quiet=True):
        def work():
            try:
                info = update_info()
                b = int(info.get("build", 0))
                self.update_avail = info if (APP_BUILD and b > APP_BUILD) \
                    else None
                self.update_err = ""
                if not quiet:
                    self.q.put(("status", "🆕 Update available - build "
                                f"{b}" if self.update_avail else
                                f"✔ KeyPresser is up to date ({APP_VERSION})"))
            except Exception as e:
                self.update_err = str(e)
                if not quiet:
                    self.q.put(("status", f"✖ update check: {e}"))
        threading.Thread(target=work, daemon=True).start()

    def _update_tick(self):
        if not self.args.no_settings or os.environ.get("KP_UPDATE_URL"):
            self.check_update()
        self.root.after(6 * 3600 * 1000, self._update_tick)

    def do_update(self):
        """Download + install, then close (the helper restarts us)."""
        if self.updating:
            return False, "already updating"
        if self.running():
            self.stop.set()
        self.updating = True

        def prog(f):
            self.update_prog = f

        def work():
            try:
                install_update(prog)
                self.q.put(("status", "⬆ Installing update - KeyPresser "
                                      "restarts in a few seconds…"))
                self.root.after(800, self._close_for_update)
            except Exception as e:
                self.updating = False
                self.q.put(("status", f"✖ update failed: {e}"))
        threading.Thread(target=work, daemon=True).start()
        return True, "⬆ Downloading the update…"

    # ------------------------------------------- 🌙 keep running / start up
    def _instance_server(self):
        import socket
        try:
            srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            srv.bind(("127.0.0.1", 0))
            srv.listen(4)
            os.makedirs(os.path.dirname(INSTANCE_FILE), exist_ok=True)
            with open(INSTANCE_FILE, "w", encoding="utf-8") as f:
                json.dump({"port": srv.getsockname()[1],
                           "pid": os.getpid()}, f)
        except Exception:
            return
        while True:
            try:
                c, _ = srv.accept()
                with c:
                    c.settimeout(2)
                    data = c.recv(32)
                    c.sendall(b"ok")
                if data.startswith(b"show"):
                    self.q.put(("show_window", None))
            except Exception:
                time.sleep(0.2)

    def show_window(self):
        """Bring KeyPresser to the front (also after running hidden)."""
        if self.ui_mode == "web" and not os.environ.get("KP_CLASSIC"):
            if not (self.webui and self.web_on and self.webui.window_alive()):
                if self.open_web(quiet=True):
                    return
            else:
                return
        self.root.deiconify()
        self.root.lift()
        try:
            self.root.attributes("-topmost", True)
            self.root.after(300, lambda: self.root.attributes(
                "-topmost", getattr(self, "on_top", False)))
            self.root.focus_force()
        except Exception:
            pass

    def close_button(self):
        if self.bg_close:
            self.hide_to_back()
        else:
            self.close()

    def hide_to_back(self):
        self._save_settings()
        if self.webui and self.web_on:
            self.web_on = False
            self.webui.close_window()
        self.root.withdraw()
        self._bg_note()

    def _bg_note(self):
        self.q.put(("status", "🌙 KeyPresser keeps running in the back "
                              "(open it again to see it)"))
        self.log("hidden - still running in the background")

    def set_autostart(self, on):
        self._as_t = 0
        try:
            autostart_set(on)
        except Exception as e:
            return False, f"could not change it: {e}"
        return True, ("🚀 Starts with Windows (hidden) when you sign in"
                      if on else "Won't start with Windows")

    def _autostart_cached(self):
        t = time.time()
        if t - getattr(self, "_as_t", 0) > 3:
            self._as_v, self._as_t = autostart_on(), t
        return self._as_v

    # ---------------------------------------------------------- ⏰ start later
    def start_later(self, at, awake=True, quiet=False):
        if self.running():
            return False, "KeyPresser is running - stop it first"
        self.sched = {"at": float(at), "awake": bool(awake),
                      "quiet": bool(quiet)}
        self._save_settings()
        self._awake()
        self._sched_win()
        t = time.strftime("%H:%M", time.localtime(at))
        self.log(f"start later {t} awake={int(bool(awake))}")
        return True, (f"⏰ starts at {t} (in {left_text(at - time.time())})"
                      + (" · ☕ PC kept awake" if awake else ""))

    def cancel_later(self):
        had = self.sched is not None
        self.sched = None
        self._save_settings()
        self._awake()
        self._sched_win()
        if had:
            self.log("start later cancelled")
            self.status.set("⏰ Timer cancelled")
        return True, ("⏰ timer cancelled" if had else "there was no timer")

    def _awake(self):
        on = bool(self.running() or (self.sched and self.sched["awake"]))
        if on != getattr(self, "_awake_on", None):
            self._awake_on = on
            keep_awake(on)

    def _sched_tick(self):
        try:
            sc = self.sched
            self._awake()
            if sc:
                left = sc["at"] - time.time()
                if left <= 0:
                    self.sched = None
                    self._save_settings()
                    self._sched_win()
                    if not self.running():
                        if sc.get("quiet"):
                            self._remote_run_t = time.time()
                        self.log("start later: starting")
                        self.start()
                else:
                    msg = f"⏰ Starts in {left_text(left)}"
                    if not self.running():
                        self.status.set(msg + " · " + time.strftime(
                            "%H:%M", time.localtime(sc["at"])))
                    lb = getattr(self, "_sw_lbl", None)
                    if lb is not None:
                        lb.config(text=msg)
        except Exception:
            pass
        self.root.after(1000, self._sched_tick)

    def _sched_win(self):
        """A small always-visible countdown in the corner of the screen."""
        w = getattr(self, "_sw", None)
        if not self.sched:
            if w is not None:
                try:
                    w.destroy()
                except Exception:
                    pass
            self._sw = self._sw_lbl = None
            return
        if w is not None:
            return
        w = self._sw = tk.Toplevel(self.root)
        w.overrideredirect(True)
        w.attributes("-topmost", True)
        w.configure(bg="#1e1b4b")
        f = tk.Frame(w, bg="#1e1b4b", padx=12, pady=8)
        f.pack()
        self._sw_lbl = tk.Label(f, text="⏰", bg="#1e1b4b", fg="white",
                                font=(FONT, sz(14), "bold"))
        self._sw_lbl.pack(side="left", padx=(0, 10))
        sub = tk.Label(f, text=("☕ PC stays awake" if self.sched["awake"]
                                else ""), bg="#1e1b4b", fg="#a5b4fc",
                       font=(FONT, sz(9)))
        sub.pack(side="left", padx=(0, 8))
        big_button(f, "▶ Now", lambda: (self.cancel_later(), self.start()),
                   bg="#16a34a", abg="#22c55e", size=10, padx=8, pady=3
                   ).pack(side="left", padx=(0, 4))
        big_button(f, "✖", self.cancel_later, bg="#b91c1c", abg="#dc2626",
                   size=10, padx=8, pady=3).pack(side="left")
        w.update_idletasks()
        sw_, sh_ = w.winfo_screenwidth(), w.winfo_screenheight()
        w.geometry(f"+{sw_ - w.winfo_reqwidth() - 16}+"
                   f"{sh_ - w.winfo_reqheight() - 60}")

    def later_dialog(self):
        """⏰ Classic window: pick when to start."""
        if self.running():
            messagebox.showinfo("KeyPresser", "Stop KeyPresser first.",
                                parent=self.root)
            return
        d = tk.Toplevel(self.root)
        d.title("⏰ Start later")
        d.configure(bg=self.BG, padx=18, pady=14)
        d.attributes("-topmost", True)
        d.transient(self.root)
        val = tk.StringVar(value="60")
        unit = tk.StringVar(value="minutes")
        at = tk.StringVar(value="")
        awake = tk.BooleanVar(value=True)
        tk.Label(d, text="Start the open sequence in…", bg=self.BG,
                 font=(FONT, sz(12), "bold")).pack(anchor="w")
        q = tk.Frame(d, bg=self.BG)
        q.pack(fill="x", pady=(6, 4))
        for t, v, u in (("15 min", "15", "minutes"), ("30 min", "30",
                        "minutes"), ("1 hour", "1", "hours"),
                        ("2 hours", "2", "hours")):
            big_button(q, t, lambda v=v, u=u: (val.set(v), unit.set(u),
                                               at.set("")),
                       bg="#6366f1", abg="#818cf8", size=10,
                       padx=8, pady=4).pack(side="left", padx=(0, 4))
        r1 = tk.Frame(d, bg=self.BG)
        r1.pack(fill="x", pady=4)
        NumField(r1, val, step=5, minv=1, maxv=10000, width=6).pack(
            side="left")
        ttk.Combobox(r1, textvariable=unit, values=["minutes", "hours"],
                     width=8, state="readonly").pack(side="left", padx=6)
        r2 = tk.Frame(d, bg=self.BG)
        r2.pack(fill="x", pady=4)
        tk.Label(r2, text="…or at a time (like 14:30):", bg=self.BG,
                 font=(FONT, sz(11))).pack(side="left")
        tk.Entry(r2, textvariable=at, width=8, font=(FONT, sz(12))).pack(
            side="left", padx=6)
        Toggle(d, "☕ Keep the PC awake (no sleep, screen stays on)",
               awake).pack(fill="x", pady=(8, 4))

        def go():
            try:
                t_ = parse_later({"at": at.get()} if at.get().strip() else
                                 {unit.get(): val.get()})
            except ValueError as e:
                messagebox.showerror("⏰", str(e), parent=d)
                return
            ok, m = self.start_later(t_, awake.get())
            d.destroy()
            self.status.set(m)
        b = tk.Frame(d, bg=self.BG)
        b.pack(fill="x", pady=(10, 0))
        big_button(b, "⏰ Set timer", go, bg="#4f46e5", abg="#6366f1",
                   size=12, pady=7).pack(side="right")
        if self.sched:
            big_button(b, "✖ Cancel the timer", lambda: (self.cancel_later(),
                                                         d.destroy()),
                       bg="#b91c1c", abg="#dc2626", size=11, pady=7
                       ).pack(side="left")

    def _pin_look(self):
        b = getattr(self, "pin_btn", None)
        if b is None:
            return
        on = getattr(self, "on_top", False)
        try:
            b.config(bg="#f59e0b" if on else "#4338ca",
                     activebackground="#fbbf24" if on else "#6366f1")
        except Exception:
            pass

    def toggle_on_top(self, on=None):
        self.on_top = (not getattr(self, "on_top", False)) if on is None \
            else bool(on)
        try:
            self.root.attributes("-topmost", self.on_top)
        except Exception:
            pass
        self._pin_look()
        self._save_settings()
        return self.on_top

    def _sched_snap(self):
        sc = getattr(self, "sched", None)
        if not sc:
            return None
        return {"at": sc["at"], "left": max(0, round(sc["at"] - time.time())),
                "awake": sc["awake"],
                "at_text": time.strftime("%H:%M", time.localtime(sc["at"]))}

    def _ai_snap(self):
        a = getattr(self, "last_ai", None)
        if not a:
            return None
        return {"text": str(a.get("text", ""))[:8000], "ok": a.get("ok"),
                "var": a.get("var"), "how": a.get("how"),
                "err": a.get("err", ""), "mail": a.get("mail", "")[:3000],
                "time": a.get("time")}

    def _send_report(self, rp, end):
        """📋 After ▶ Run from the server: what the step did, read, set."""
        before = rp.pop("before", {})
        changed = []
        for k_, v_ in (rp.pop("vars", None) or {}).items():
            if k_ in ("loop", "rep", "index"):
                continue
            nv = v_ if isinstance(v_, str) else fmt(v_)
            ov = before.get(k_)
            if ov is None or str(ov) != nv:
                changed.append({"name": k_, "old": ov, "new": nv[:20000]})
        rp["changed"] = changed
        rp["end"] = str(end)
        rp["ok"] = not str(end).startswith(("✖", "Stopped"))
        rp["took"] = round(time.time() - rp.pop("t0"), 1)
        pic = rp.pop("pic", True)

        def work():
            import base64 as _b64
            if pic:
                try:
                    img, _ = screen_jpeg(1100, 60)
                    rp["pic"] = _b64.b64encode(img).decode()
                except Exception:
                    pass
            try:
                _rhttp("POST", "/api/runresult", body=rp, timeout=30)
            except Exception as e:
                self.log(f"run report not sent: {e}")
        threading.Thread(target=work, daemon=True).start()

    def startup_dialog(self):
        d = tk.Toplevel(self.root)
        d.title("Start-up & background")
        d.configure(bg="#ffffff", padx=18, pady=14)
        d.transient(self.root)
        d.resizable(False, False)
        auto = tk.BooleanVar(value=autostart_on())
        bg = tk.BooleanVar(value=self.bg_close)
        tk.Label(d, text="🚀 Start-up & background", bg="#ffffff",
                 font=(FONT, 14, "bold")).pack(anchor="w")

        def ch_auto():
            ok, m = self.set_autostart(auto.get())
            info.config(text=m, fg="#15803d" if ok else "#be123c")
            auto.set(autostart_on())

        def ch_bg():
            self.bg_close = bg.get()
            self._save_settings()
            info.config(text="Closing the window now keeps KeyPresser "
                        "running" if self.bg_close else
                        "Closing the window now quits KeyPresser",
                        fg="#15803d")
        for var, txt, fn in (
                (auto, "Start KeyPresser with Windows (hidden, connects to "
                       "the server)", ch_auto),
                (bg, "Keep running when I close the window (remote control "
                     "stays on)", ch_bg)):
            tk.Checkbutton(d, text=txt, variable=var, command=fn,
                           bg="#ffffff", font=(FONT, 11), anchor="w",
                           activebackground="#ffffff").pack(fill="x",
                                                            pady=(8, 0))
        tk.Label(d, text="To open it again: start KeyPresser like always - "
                 "it shows the one that is running.\nIt runs after you sign "
                 "in to Windows (Windows doesn't let normal apps run before "
                 "that).", bg="#ffffff", fg="#64748b", justify="left",
                 font=(FONT, 9)).pack(anchor="w", pady=(10, 0))
        info = tk.Label(d, text="", bg="#ffffff", font=(FONT, 10))
        info.pack(anchor="w", pady=(6, 0))
        row = tk.Frame(d, bg="#ffffff")
        row.pack(fill="x", pady=(12, 0))
        big_button(row, "⏻ Quit KeyPresser", self.close, bg="#e11d48",
                   abg="#f43f5e", size=10).pack(side="left")
        big_button(row, "Close", d.destroy, size=10).pack(side="right")

    def _close_for_update(self):
        try:
            self.close()
        finally:
            os._exit(0)

    def remote_exec(self, c):
        """A command from the server (runs on the main thread)."""
        n = c.get("cmd")
        if n in ("start", "run_step", "restart_project", "open_project"):
            # 🤫 from the server: only the small step panel, not the app
            self._remote_run_t = time.time()
        run = self.running()
        if n == "steppics":
            m_ = c.get("mode")
            if m_ not in ("off", "fail", "every"):
                return False, "mode must be off, fail or every"
            REMOTE["steppics"] = m_
            self._save_settings()
            return True, {"off": "📷 step pictures off",
                          "fail": "📷 a picture when a step fails",
                          "every": "📷 a picture after every step"}[m_]
        if n == "update_app":
            if not getattr(sys, "frozen", False):
                return False, "not an .exe"
            return self.do_update()
        if n == "check_update":
            self.check_update(quiet=False)
            return True, f"this PC has {APP_VERSION}"
        if n == "run_step":
            # ▶ run one step or a whole group once, as a test
            if run:
                return False, "KeyPresser is running - stop it first"
            st = c.get("step")
            if st is None:
                path = c.get("path") or []
                try:
                    L = self.steps
                    for k_, p_ in enumerate(path):
                        j_ = int(p_) - 1 if c.get("one_based") else int(p_)
                        if j_ < 0:
                            raise IndexError
                        st = L[j_]
                        if k_ < len(path) - 1:
                            L = st.get("steps") or []
                except (IndexError, ValueError, TypeError, AttributeError):
                    return False, "there is no such step in this sequence"
                if st is None:
                    return False, "which step?"
            try:
                st = validate_step(json.loads(json.dumps(st)))
            except ValueError as e:
                return False, f"✖ {e}"
            if st.get("type") != "wait":
                st["amin"] = st["amax"] = 0
            # 📋 note what it does, to show the server a report at the end
            self.report = {"id": c.get("id"), "t0": time.time(),
                           "title": st.get("name") or describe(st),
                           "type": st.get("type", ""), "did": [],
                           "reads": [], "vars": None,
                           "before": dict(self.gvars, **self.pvars),
                           "pic": c.get("pic", True)}
            self._launch(lambda: self.work_sequence(
                {"steps": [st], "loops": 1,
                 "delay": max(0, min(30, fnum(c.get("delay"), 1)))},
                test=True))
            return True, "▶ running once: " + (st.get("name") or describe(st))
        if n == "start":
            if run:
                return True, "already running"
            self.start()
            return (self.running(), "started" if self.running() else
                    "could not start (no steps?)")
        if n == "start_later":
            try:
                at_ = parse_later(c)
            except ValueError as e:
                return False, str(e)
            return self.start_later(at_, c.get("awake", True), quiet=True)
        if n == "cancel_later":
            return self.cancel_later()
        if n == "stop":
            if not run:
                return True, "was not running"
            self.stop.set()
            return True, "stopping"
        if n in ("pause", "resume"):
            if not run:
                return False, "not running"
            if (n == "pause") != self.pause.is_set():
                self.toggle_pause()
            return True, "paused" if n == "pause" else "resumed"
        if n == "restart_project":
            def go():
                if self.seqs:
                    self.switch_seq(0, save=False)
                self.start()
            self._after_stop(go) if run else go()
            return True, "restarting the project from step 1"
        if n == "open_project":
            name = str(c.get("name", ""))
            if name not in list_projects():
                return False, f"no project \u201c{name}\u201d on this PC"
            self._after_stop(lambda: self._chain_to(name)) if run else \
                self._chain_to(name)
            return True, f"opening \u201c{name}\u201d"
        if n == "restart_app":
            self.root.after(400, lambda: self._restart_app(run))
            return True, "restarting KeyPresser"
        if n in ("skip_step", "next_loop", "goto_step"):
            if not run:
                return False, "not running"
            if self.mode() != "sequence":
                return False, "only works when a sequence is running"
            self.rjump = ("goto", max(1, int(fnum(c.get("n"), 1)))) \
                if n == "goto_step" else (n,)
            return True, {"skip_step": "skipping this step",
                          "next_loop": "going to the next loop"}.get(
                n, f"going to step {self.rjump[-1]}")
        if n == "set_var":
            nm, val = str(c.get("name", "")).strip(), str(c.get("value", ""))
            if not VAR_RE.match(nm):
                return False, "bad variable name"
            if run:
                self.rset.append((nm, val))
                return True, f"{nm} = {val} (this run)"
            tgt = (self.gvars if nm in self.gvars and nm not in self.pvars
                   else self.pvars)
            tgt[nm] = val
            APP_VARS[nm] = val
            self._save_settings()
            return True, f"{nm} = {val} (saved)"
        if n == "get_terms":
            return False, "search terms sync comes in the next update"
        if n == "get_file":
            rel = str(c.get("path", ""))
            path = remote_file_path(rel)
            if not self.args.no_settings:
                self._save_settings()          # the file shows what you see
            if not os.path.exists(path):
                return False, "the file is not there"
            with open(path, encoding="utf-8") as f:
                text = f.read()
            return True, {"path": rel, "text": text,
                          "mtime": os.path.getmtime(path)}
        if n == "put_file":
            rel = str(c.get("path", ""))
            path = remote_file_path(rel)
            text = str(c.get("text", ""))
            try:
                data = json.loads(text)
            except ValueError as e:
                return False, f"not valid JSON: {e}"
            if not isinstance(data, dict):
                return False, "the file must be a JSON object { … }"
            is_settings = os.path.normcase(os.path.abspath(path)) == \
                os.path.normcase(os.path.abspath(SETTINGS_FILE))
            if is_settings:
                # settings may come from another PC: keep THIS PC's server
                # connection and Gemini key (they only work on this PC)
                mine = self._state()
                data["remote"] = mine["remote"]
                data["gemini_key"] = mine["gemini_key"]
                text = json.dumps(data, indent=1, ensure_ascii=False)
            elif rel.startswith("projects/"):
                if not isinstance(data.get("seqs"), list):
                    return False, ("this is not a KeyPresser project "
                                   "(no \"seqs\" list)")
                data.setdefault("keypresser_project", 1)
            cur = os.path.normcase(os.path.abspath(path)) in (
                os.path.normcase(os.path.abspath(SETTINGS_FILE)),
                os.path.normcase(os.path.abspath(project_path(self.project))))
            if cur and run and not c.get("force"):
                return False, ("KeyPresser is running - stop it first, or "
                               "tick “stop and restart”")
            os.makedirs(os.path.dirname(path), exist_ok=True)
            if os.path.exists(path):
                shutil.copy2(path, path + ".bak")       # one step undo
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
            if cur:                       # in use now: load it fresh
                self.no_save = True
                self.root.after(400, lambda: self._restart_app(False))
                return True, "saved - KeyPresser restarts to load it"
            self._plist_t = 0                    # show a new project at once
            return True, ("saved - new project “" + rel[9:-5] + "”"
                          if not os.path.exists(path + ".bak") else "saved")
        return False, "unknown command"

    def _restart_app(self, was_running):
        args = [a_ for a_ in sys.argv[1:] if a_ != "--start"]
        if was_running:
            args.append("--start")
        if getattr(sys, "frozen", False):
            cmd = [sys.executable] + args
        else:
            cmd = [sys.executable, os.path.abspath(sys.argv[0])] + args
        self.stop.set()
        try:
            env = {k: v for k, v in os.environ.items()
                   if not k.upper().startswith(("_PYI", "_MEI"))}
            env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
            env["KP_RESTARTED"] = "1"
            subprocess.Popen(cmd, close_fds=True, env=env)
        except Exception as e:
            self.status.set(f"✖ restart failed: {e}")
            return
        self.close()

    def open_script(self):
        if self.running():
            return
        r = ScriptDialog(self).run()
        if not r or r[1] is None:
            return
        self.apply_script(*r)

    def apply_script(self, what, d):
        if what == "This sequence":
            q = self.seqs[self.cur]
            q["steps"] = d["steps"]
            for k in ("loops", "then", "then_seq", "then_project"):
                if k in d:
                    q[k] = d[k]
            if d.get("name") and d["name"] != q["name"]:
                names = {x["name"].lower() for x in self.seqs if x is not q}
                if d["name"].lower() not in names:
                    q["name"] = d["name"]
            i = self.cur
        else:
            self.seqs = d["seqs"]
            if isinstance(d.get("vars"), dict):
                self.pvars = d["vars"]
                APP_VARS.clear()
                APP_VARS.update(self.gvars)
                APP_VARS.update(self.pvars)
            i = min(self.cur, len(self.seqs) - 1)
        self.cur = -1
        self.switch_seq(i)
        self._update_seq_btn()
        self._save_settings()
        self.status.set("✔ Steps updated from the script view")

    def open_vars(self):
        if self.running():
            return
        r = VarsDialog(self).run()
        if r:
            self.gvars, self.pvars = r
            APP_VARS.clear()
            APP_VARS.update(self.gvars)
            APP_VARS.update(self.pvars)
            self._save_settings()
            self.status.set(f"🏷 {len(self.pvars)} project + "
                            f"{len(self.gvars)} global variables")

    def _chain_to(self, name):
        """A sequence said: when done, open this project and START it."""
        if self.running():
            return
        if name not in list_projects():
            self.status.set(f"✖ Project \u201c{name}\u201d not found")
            if self.args.quit_when_done:
                self.close()
            return
        self.switch_project(name, force=True)
        if self.project != name:
            return
        if hasattr(self, "nb"):
            self.nb.select(0)                 # Sequence tab
        if self.seqs:
            self.switch_seq(0, save=False)    # start from its 1st sequence
        self.log(f"project opened {name}")
        self.start()

    def open_projects(self):
        if self.running():
            return
        if self.args.no_settings and not self.args.open_projects:
            self.status.set("Projects are off in test mode")
            return
        r = ProjectsDialog(self).run()
        if r and r != self.project:
            self.switch_project(r)
        elif hasattr(self, "proj_btn"):
            self.proj_btn.config(text=f"📁  {self.project}  ▾")

    def _apply_cli(self):
        a = self.args
        if a.point:
            self.points = []
            for spec in a.point:
                x, y, mn, mx = (float(v) for v in spec.split(","))
                self.points.append({"x": int(x), "y": int(y), "min": mn,
                                    "max": mx, "click": "Left"})
        if a.link:
            self.links = []
            for spec in a.link:
                parts = spec.split("|")
                if len(parts) >= 3:
                    self.links.append({"url": fix_url(parts[0]),
                                       "mode": "loop",
                                       "min": float(parts[1]),
                                       "max": float(parts[2])})
                else:
                    self.links.append({"url": fix_url(parts[0]),
                                       "mode": "once", "min": 30, "max": 60})
        if a.seq_file:
            with open(a.seq_file, encoding="utf-8") as f:
                d = json.load(f)
            if isinstance(d.get("vars"), dict):
                self.pvars = dict(d["vars"])
                APP_VARS.update(self.pvars)
            if "seqs" in d:
                self.seqs = d["seqs"]
            else:
                self.seqs = [{"name": d.get("name", "Test"),
                              "loops": str(d.get("loops", 0)),
                              "steps": d.get("steps", [])}]
            self.cur = -1
            self.switch_seq(0, save=False)
        if a.seq:
            for i, sq in enumerate(self.seqs):
                if sq["name"].lower() == a.seq.lower():
                    self.switch_seq(i, save=False)
        if a.tab:
            self.nb.select({"sequence": 0, "keyboard": 1, "key": 1,
                            "mouse": 2, "clicks": 2,
                            "links": 3}.get(a.tab, 0))

    # ---------------------------------------------------------- UI
    def _style(self):
        st = ttk.Style(self.root)
        try:
            st.theme_use("clam")
        except Exception:
            pass
        st.configure(".", font=(FONT, sz(12)), background=self.BG)
        st.configure("TFrame", background=self.BG)
        st.configure("TNotebook", background=self.BG, borderwidth=0)
        st.configure("TNotebook", tabmargins=(0, 4, 0, 0))
        st.configure("TNotebook.Tab", font=(FONT, sz(13), "bold"),
                     padding=(sz(18), sz(10)), background="#e9edfb",
                     foreground="#4338ca", borderwidth=0,
                     lightcolor="#e9edfb", bordercolor=self.BG)
        st.map("TNotebook.Tab",
               background=[("selected", "#4f46e5"), ("active", "#dbe2fb")],
               foreground=[("selected", "white")],
               lightcolor=[("selected", "#4f46e5")],
               padding=[("selected", (sz(20), sz(12)))])
        st.configure("Treeview", rowheight=sz(46), font=(FONT, sz(12)),
                     fieldbackground="white", background="white",
                     foreground=INK, borderwidth=0, relief="flat")
        st.configure("Treeview.Heading", font=(FONT, sz(11), "bold"),
                     padding=8, background="#eef2ff", foreground="#3730a3",
                     relief="flat", borderwidth=0)
        st.map("Treeview.Heading", background=[("active", "#e0e7ff")])
        st.map("Treeview", background=[("selected", "#c7d2fe")],
               foreground=[("selected", "#1e1b4b")])
        st.configure("Vertical.TScrollbar", arrowsize=sz(30),
                     background="#c7d2fe", troughcolor="#eef2ff",
                     bordercolor="#eef2ff", arrowcolor="#4338ca",
                     lightcolor="#c7d2fe", darkcolor="#c7d2fe")
        st.map("Vertical.TScrollbar",
               background=[("active", "#a5b4fc")])

    def _lbl(self, master, text, size=12, bold=False, fg="#1e293b"):
        return tk.Label(master, text=text, bg=self.BG, fg=fg,
                        font=(FONT, sz(size), "bold" if bold else "normal"),
                        anchor="w", justify="left")

    def _tree(self, master, cols, height=6):
        fr = tk.Frame(master, bg=self.BG)
        tv = ttk.Treeview(fr, columns=[c[0] for c in cols], show="headings",
                          height=height, selectmode="browse")
        for cid, text, w, anchor in cols:
            tv.heading(cid, text=text)
            tv.column(cid, width=sz(w), minwidth=sz(30), anchor=anchor,
                      stretch=(anchor == "w"))
        sb = ttk.Scrollbar(fr, orient="vertical", command=tv.yview)
        tv.configure(yscrollcommand=sb.set)
        tv.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        return fr, tv

    def _btn_row(self, master, items, cols=4, size=12):
        fr = tk.Frame(master, bg=self.BG)
        for i, (text, cmd) in enumerate(items):
            soft_button(fr, text, cmd, size=size, padx=4).grid(row=i // cols, column=i % cols,
                                            sticky="ew", padx=3, pady=3)
        for c in range(cols):
            fr.columnconfigure(c, weight=1, uniform="b")
        return fr

    def _build_ui(self, s):
        a = self.args
        r = self.root
        r.title("KeyPresser")
        r.configure(bg=self.BG)
        self.on_top = bool(getattr(self, "on_top",
                                   s.get("on_top", False)))  # 📌 off = normal
        r.attributes("-topmost", self.on_top)
        r.minsize(sz(480), sz(420))

        bot = tk.Frame(r, bg=self.BG, padx=10, pady=8)
        bot.pack(side="bottom", fill="x")      # always visible
        HB = "#312e81"
        topbar = tk.Frame(r, bg=HB, padx=10, pady=8)
        topbar.pack(side="top", fill="x")
        gradient_strip(r, 5).pack(side="top", fill="x")
        tk.Label(topbar, text="⌨ KeyPresser", bg=HB, fg="white",
                 font=(FONT, sz(15), "bold")).pack(side="left",
                                                    padx=(2, 10))
        self.proj_btn = big_button(topbar, f"📁  {self.project}  ▾",
                                   self.open_projects, bg="#4f46e5",
                                   abg="#6366f1", size=12, padx=12, pady=7)
        self.proj_btn.pack(side="left")
        keyboard_button(topbar).pack(side="right")
        self.pin_btn = big_button(topbar, "📌", self.toggle_on_top,
                                  bg="#4338ca", abg="#6366f1", size=11,
                                  padx=9, pady=6)
        self.pin_btn.pack(side="right", padx=(0, 6))
        big_button(topbar, "⏰", self.later_dialog, bg="#4338ca",
                   abg="#6366f1", size=11, padx=9, pady=6
                   ).pack(side="right", padx=(0, 6))
        self._pin_look()
        big_button(topbar, "🚀", self.startup_dialog, bg="#0f766e",
                   abg="#14b8a6", size=11, padx=9, pady=6
                   ).pack(side="right", padx=(0, 6))
        big_button(topbar, "🌐 New look", self.open_web, bg="#db2777",
                   abg="#ec4899", size=11, padx=9, pady=6
                   ).pack(side="right", padx=(0, 6))
        self.cloud_btn = big_button(topbar, "☁", self.open_connect,
                                    bg="#4338ca", abg="#6366f1", size=12,
                                    padx=9, pady=6)
        self.cloud_btn.pack(side="right", padx=(0, 6))
        big_button(topbar, "📝", self.open_script, bg="#0891b2",
                   abg="#06b6d4", size=12, padx=9, pady=6
                   ).pack(side="right", padx=(0, 6))
        big_button(topbar, "🏷 Vars", self.open_vars, bg="#0891b2",
                   abg="#06b6d4", size=11, padx=10, pady=7
                   ).pack(side="right", padx=(0, 6))
        big_button(topbar, "⛶", self.toggle_zoom, bg="#4338ca",
                   abg="#6366f1", size=13, padx=10, pady=5
                   ).pack(side="right", padx=(0, 6))
        big_button(topbar, f"Aa  {self.ui_size}", self.next_ui_size,
                   bg="#4338ca", abg="#6366f1", size=11, padx=12, pady=7
                   ).pack(side="right", padx=(0, 6))
        self.nb = ttk.Notebook(r)
        self.nb.pack(fill="both", expand=True, padx=8, pady=(8, 0))
        self.nb.bind("<<NotebookTabChanged>>",
                     lambda e: self._update_start_text())

        # ---------------- Sequence tab
        sq = tk.Frame(self.nb, bg=self.BG, padx=10, pady=10)
        self.nb.add(sq, text=" ▶ Sequence ")
        top = tk.Frame(sq, bg=self.BG)
        top.pack(fill="x", pady=(0, 4))
        self.seq_btn = big_button(top, "", self.open_seq_list, bg="#7c3aed",
                                  abg="#8b5cf6", size=14, pady=10)
        self.seq_btn.pack(side="left", fill="x", expand=True)
        big_button(top, "➕ New", self.new_seq, bg="#7c3aed", abg="#8b5cf6",
                   size=13, pady=10).pack(side="left", padx=(6, 0))
        self._lbl(sq, "Steps run from top to bottom, then start again.",
                  fg="#555").pack(anchor="w")
        # everything under the list sits at the bottom, so when space is
        # short the LIST gives up room (not the buttons), and when the
        # window is stretched the list gets all the extra room
        low = tk.Frame(sq, bg=self.BG)
        low.pack(side="bottom", fill="x")
        fr, self.stree = self._tree(sq, [("n", "#", 36, "center"),
                                         ("name", "Name", 120, "w"),
                                         ("step", "Step", 250, "w"),
                                         ("run", "Runs", 70, "center"),
                                         ("wait", "Then wait", 110,
                                          "center")], height=6)
        fr.pack(fill="both", expand=True, pady=(6, 0))
        self.grip = tk.Label(low, text="═══   ⇕  drag here to make the list "
                                      "bigger / smaller   ═══",
                             bg="#e0e7ff", fg="#555", font=(FONT, sz(9)),
                             cursor="sb_v_double_arrow", pady=sz(4))
        self.grip.pack(fill="x", pady=(0, 6))
        self.grip.bind("<ButtonPress-1>", self._grip_press)
        self.grip.bind("<B1-Motion>", self._grip_move)
        self.stree.bind("<Double-1>", lambda e: self.edit_step())
        ar = tk.Frame(low, bg=self.BG)
        ar.pack(fill="x", pady=(0, 4))
        big_button(ar, "➕  Add step", self.add_step, bg=GREEN, abg=GREEN_A,
                   size=14, pady=12).pack(side="left", fill="x", expand=True)
        big_button(ar, "⏺  Record", self.start_recording, bg=RED,
                   abg=RED_A, size=14, pady=12).pack(side="left",
                                                     padx=(6, 0))
        self._btn_row(low, [("✏ Edit", self.edit_step),
                           ("🗑 Delete", self.delete_step),
                           ("▲ Up", lambda: self.move_step(-1)),
                           ("▼ Down", lambda: self.move_step(1)),
                           ("⧉ Copy", self.copy_step),
                           ("▶ Test", self.test_step)],
                      cols=6, size=11).pack(fill="x")
        lr = tk.Frame(low, bg=self.BG)
        lr.pack(anchor="w", pady=(10, 0))
        self._lbl(lr, "Repeat whole sequence:  ", bold=True).pack(side="left")
        self.loops = tk.StringVar(
            value=str(self.seqs[self.cur].get("loops", "0")))
        NumField(lr, self.loops, step=1).pack(side="left")
        self._lbl(lr, "  times (0 = forever)").pack(side="left")
        wd = tk.Frame(low, bg=self.BG)
        wd.pack(fill="x", pady=(6, 0))
        self._lbl(wd, "When finished:  ", bold=True).pack(side="left")
        cur_sq = self.seqs[self.cur]
        self.then_var = tk.StringVar(value={"next": "Next sequence",
                                            "goto": "Go to sequence",
                                            "project": "Open project"}.get(
            cur_sq.get("then"), "Stop"))
        self.then_seq = tk.StringVar(value=cur_sq.get("then_seq", ""))
        self.then_proj = tk.StringVar(value=cur_sq.get("then_project", ""))
        Choice(wd, self.then_var, WHEN_DONE, cols=4, size=10
               ).pack(side="left", fill="x", expand=True)
        self.then_row = tk.Frame(low, bg=self.BG)
        self._lbl(self.then_row, "   then run:  ").pack(side="left")
        seq_chooser(self.then_row, self.then_seq,
                    lambda: [q["name"] for q in self.seqs], self.root
                    ).pack(side="left", fill="x", expand=True)
        self.proj_row = tk.Frame(low, bg=self.BG)
        self._lbl(self.proj_row, "   then open project:  ").pack(side="left")
        pb = soft_button(self.proj_row, "", None, size=12)

        def _pdraw(*a):
            pb.config(text=f"📁  {self.then_proj.get() or '(choose)'}   ▾")

        def _ppick():
            names = [n for n in list_projects() if n != self.project]
            if not names:
                messagebox.showinfo("Open project", "Make another project "
                                    "first (📁 at the top → New).",
                                    parent=self.root)
                return
            r = ChoicePicker(self.root, "Open project",
                             "When this sequence is done, open:",
                             names, self.then_proj.get()).run()
            if r:
                self.then_proj.set(r)
        pb.config(command=_ppick)
        self.then_proj.trace_add("write", _pdraw)
        _pdraw()
        pb.pack(side="left", fill="x", expand=True)
        self._lbl(self.proj_row, "  and START it", fg="#059669"
                  ).pack(side="left")
        self.then_var.trace_add("write", lambda *a: self._then_changed())
        self.then_seq.trace_add("write", lambda *a: self._then_changed())
        self.then_proj.trace_add("write", lambda *a: self._then_changed())
        self._then_changed(save=False)

        # ---------------- Key timer tab
        kf = tk.Frame(self.nb, bg=self.BG, padx=14, pady=14)
        self.nb.add(kf, text=" ⌨ Key ")
        self._lbl(kf, "Press a key again and again (own timer).",
                  fg="#555").pack(anchor="w")
        self.key_on = tk.BooleanVar(value=False if a.no_key
                                    else s.get("key_on", True))
        Toggle(kf, "Press key", self.key_on).pack(fill="x", pady=8)
        k = a.key if a.key else s.get("key", "Right Arrow (next)")
        self.key = tk.StringVar(value=k)
        kr = tk.Frame(kf, bg=self.BG)
        kr.pack(fill="x", pady=4)
        self._lbl(kr, "Key:  ", bold=True).pack(side="left")
        self.key_btn = big_button(kr, "", self.choose_key, size=13)
        self.key_btn.pack(side="left", fill="x", expand=True)
        self.key.trace_add("write", lambda *x: self.key_btn.config(
            text=self.key.get() + "   ▾"))
        self.key_btn.config(text=self.key.get() + "   ▾")

        self.kmin = tk.StringVar(value=fmt(a.min if a.min is not None
                                           else fnum(s.get("kmin", 0))))
        self.kmax = tk.StringVar(value=fmt(a.max if a.max is not None
                                           else fnum(s.get("kmax", 2))))
        self._lbl(kf, "Random gap (sec):", bold=True).pack(anchor="w",
                                                          pady=(12, 2))
        g = tk.Frame(kf, bg=self.BG)
        g.pack(anchor="w")
        NumField(g, self.kmin, step=0.5).pack(side="left")
        self._lbl(g, "  to  ").pack(side="left")
        NumField(g, self.kmax, step=0.5).pack(side="left")
        self._lbl(kf, "Stop key after (0 = never):", bold=True
                  ).pack(anchor="w", pady=(12, 2))
        self.limit = tk.StringVar(value=str(a.limit if a.limit is not None
                                            else s.get("limit", "0")))
        NumField(kf, self.limit, step=1).pack(anchor="w")

        # ---------------- Clicks timer tab
        mf = tk.Frame(self.nb, bg=self.BG, padx=10, pady=10)
        self.nb.add(mf, text=" 🖱 Clicks ")
        self.points_on = tk.BooleanVar(value=s.get("points_on", True))
        Toggle(mf, "Click these points (each on its own timer)",
               self.points_on).pack(fill="x")
        low = tk.Frame(mf, bg=self.BG)
        low.pack(side="bottom", fill="x")
        fr, self.tree = self._tree(mf, [("n", "#", 40, "center"),
                                        ("xy", "Point (X, Y)", 150, "w"),
                                        ("click", "Click", 80, "center"),
                                        ("every", "Every (sec)", 120,
                                         "center")], height=5)
        fr.pack(fill="both", expand=True, pady=6)
        self.tree.bind("<Double-1>", lambda e: self.edit_point())
        big_button(low, "📍  Pick point (tap the spot)", self.pick_point,
                   bg=GREEN, abg=GREEN_A, size=14, pady=12
                   ).pack(fill="x", pady=(0, 4))
        self._btn_row(low, [("✏ Edit", self.edit_point),
                           ("🗑 Delete", self.delete_point),
                           ("▶ Test click", self.test_point)],
                      cols=3).pack(fill="x")
        d = tk.Frame(low, bg=self.BG)
        d.pack(anchor="w", pady=(8, 0))
        self._lbl(d, "New points every  ", bold=True).pack(side="left")
        self.pmin = tk.StringVar(value=str(s.get("pmin", "10")))
        self.pmax = tk.StringVar(value=str(s.get("pmax", "20")))
        NumField(d, self.pmin, step=1, width=4).pack(side="left")
        self._lbl(d, " to ").pack(side="left")
        NumField(d, self.pmax, step=1, width=4).pack(side="left")
        self._lbl(d, " sec").pack(side="left")
        self.restore = tk.BooleanVar(value=s.get("restore", True))
        Toggle(low, "Put mouse back after each click", self.restore
               ).pack(fill="x", pady=(8, 0))
        self.mouse_pos = tk.StringVar(value="")
        tk.Label(low, textvariable=self.mouse_pos, bg=self.BG, fg="#06c",
                 font=(FONT, sz(11))).pack(anchor="w", pady=(4, 0))

        # ---------------- Links timer tab
        lf = tk.Frame(self.nb, bg=self.BG, padx=10, pady=10)
        self.nb.add(lf, text=" 🔗 Links ")
        self.links_on = tk.BooleanVar(value=s.get("links_on", True))
        Toggle(lf, "Open these links in the browser", self.links_on
               ).pack(fill="x")
        low = tk.Frame(lf, bg=self.BG)
        low.pack(side="bottom", fill="x")
        fr, self.ltree = self._tree(lf, [("n", "#", 40, "center"),
                                         ("url", "Link", 300, "w"),
                                         ("when", "When", 130, "center")],
                                    height=6)
        fr.pack(fill="both", expand=True, pady=6)
        self.ltree.bind("<Double-1>", lambda e: self.edit_link())
        big_button(low, "➕  Add link", self.add_link, bg=GREEN, abg=GREEN_A,
                   size=14, pady=12).pack(fill="x", pady=(0, 4))
        self._btn_row(low, [("✏ Edit", self.edit_link),
                           ("🗑 Delete", self.delete_link),
                           ("▶ Test open", self.test_link)],
                      cols=3).pack(fill="x")
        self._lbl(low, "Once = opens one time at Start.  Repeat = opens at "
                  "Start, then on its timer.\nEach open makes a new tab.",
                  size=10, fg="#666").pack(anchor="w", pady=(6, 0))

        # ---------------- bottom bar (shared)
        row = tk.Frame(bot, bg=self.BG)
        row.pack(fill="x")
        self._lbl(row, "Start delay (sec) ", bold=True).pack(side="left")
        self.delay = tk.StringVar(value=str(a.delay if a.delay is not None
                                            else s.get("delay", "3")))
        NumField(row, self.delay, step=1, width=3).pack(side="left")
        self.hide = tk.BooleanVar(value=s.get("hide", True))
        Toggle(row, "Small Stop button while running", self.hide
               ).pack(side="left", padx=(10, 0), fill="x", expand=True)

        sr = tk.Frame(bot, bg=self.BG)
        sr.pack(fill="x", pady=(8, 4))
        self.start_btn = big_button(sr, "", self.toggle, bg=GREEN,
                                    abg=GREEN_A, size=17, pady=14)
        self.start_btn.pack(side="left", fill="x", expand=True)
        self.pause_btn = big_button(sr, "⏸  PAUSE", self.toggle_pause,
                                    bg="#f97316", abg="#fb923c", size=15,
                                    pady=14)
        self.pause_btns = [self.pause_btn]
        if self.running():
            self.pause_btn.pack(side="left", padx=(6, 0))
        self.status = tk.StringVar(value="Ready")
        tk.Label(bot, textvariable=self.status, bg=self.BG, fg=GREEN,
                 font=(FONT, sz(12))).pack()
        self.count_var = tk.StringVar(value="")
        tk.Label(bot, textvariable=self.count_var, bg=self.BG,
                 font=(FONT, sz(12), "bold")).pack()
        self._update_start_text()
        self._update_seq_btn()
        self._fit_window()

    def _fit_window(self):
        r = self.root
        r.update_idletasks()
        sw, sh = r.winfo_screenwidth(), r.winfo_screenheight()
        # small screen / high scaling: show fewer list rows so every button
        # stays visible
        over = r.winfo_reqheight() - (sh - 90)
        if over > 0:
            rowh = 46
            try:
                rowh = int(ttk.Style().lookup("Treeview", "rowheight")) or 46
            except Exception:
                pass
            for tv in (self.stree, self.tree, self.ltree):
                cur = int(tv.cget("height"))
                tv.configure(height=max(1, cur - (over + rowh - 1) // rowh))
            r.update_idletasks()
        w = min(max(r.winfo_reqwidth(), 560), sw - 20)
        h = min(r.winfo_reqheight(), sh - 90)
        if not self._fitted:
            self._fitted = True
            g = re.match(r"^(\d+)x(\d+)\+(-?\d+)\+(-?\d+)$",
                         self.win_geom or "")
            if g and not self.args.no_settings:
                gw, gh, gx, gy = (int(v) for v in g.groups())
                w = min(max(gw, 400), sw)
                h = min(max(gh, 300), sh - 40)
                x = min(max(gx, 0), sw - 120)
                y = min(max(gy, 0), sh - 120)
                r.geometry(f"{w}x{h}+{x}+{y}")
            else:
                r.geometry(f"{w}x{h}+{max(0, (sw - w) // 2)}+10")
            if self.win_zoomed and not self.args.no_settings:
                r.after(100, lambda: r.state("zoomed"))
        # lists take whatever room the window gives them (stretch it!)
        for tv in (self.stree, self.tree, self.ltree):
            tv.configure(height=2)

    # ---------------------------------------------------------- window size
    def _is_zoomed(self):
        try:
            return self.root.state() == "zoomed"
        except tk.TclError:
            return False

    def _normal_geom(self):
        try:
            if not self._is_zoomed() and self.root.winfo_width() > 100:
                self.win_geom = self.root.geometry()
        except tk.TclError:
            pass
        return self.win_geom

    def toggle_zoom(self):
        if self._is_zoomed():
            self.root.state("normal")
        else:
            self._normal_geom()
            self.root.state("zoomed")

    def _grip_press(self, e):
        if self._is_zoomed():
            self.root.state("normal")
            self.root.update_idletasks()
        self._g0 = (e.y_root, self.root.winfo_width(),
                    self.root.winfo_height())

    def _grip_move(self, e):
        y0, w0, h0 = getattr(self, "_g0", (e.y_root, self.root.winfo_width(),
                                          self.root.winfo_height()))
        room = self.root.winfo_screenheight() - self.root.winfo_y() - 30
        nh = int(min(max(h0 + e.y_root - y0, 360), room))
        self.root.geometry(f"{w0}x{nh}")

    def mode(self):
        if self.args.mode:
            return self.args.mode
        return "sequence" if self.nb.index("current") == 0 else "timers"

    def _update_start_text(self):
        if not hasattr(self, "start_btn") or self.running():
            return
        nm = self.seqs[self.cur]["name"] if self.seqs else ""
        txt = (f"▶  START:  {nm}" if self.mode() == "sequence"
               else "▶  START TIMERS  (Key + Clicks + Links)")
        self.start_btn.config(text=txt, bg=GREEN, activebackground=GREEN_A)

    def _refresh_all(self):
        self._refresh_steps()
        self._refresh_points()
        self._refresh_links()

    def _refresh_steps(self, select=None):
        self._update_seq_btn()
        self._update_start_text()
        self.stree.delete(*self.stree.get_children())
        self._stripes()
        for i, st in enumerate(self.steps):
            self.stree.insert("", "end", iid=str(i), tags=("odd" if i % 2 else "even",), values=(
                i + 1, st.get("name", ""), describe(st),
                "Once" if st.get("run") == "once" else "Every",
                span(st.get("amin", 0), st.get("amax", 0)) + " s"))
        if select is not None and 0 <= select < len(self.steps):
            self.stree.selection_set(str(select))
            self.stree.see(str(select))

    def _stripes(self):
        for tv in (self.stree, self.tree, self.ltree):
            tv.tag_configure("odd", background="#f6f7ff")
            tv.tag_configure("even", background="white")

    def _refresh_points(self):
        self.tree.delete(*self.tree.get_children())
        for i, p in enumerate(self.points):
            self.tree.insert("", "end", iid=str(i), tags=("odd" if i % 2 else "even",), values=(
                i + 1, f"{p['x']}, {p['y']}", p.get("click", "Left"),
                span(p["min"], p["max"])))

    def _refresh_links(self):
        self.ltree.delete(*self.ltree.get_children())
        for i, l in enumerate(self.links):
            when = ("Once" if l["mode"] == "once"
                    else f"Every {span(l['min'], l['max'])}s")
            self.ltree.insert("", "end", iid=str(i), tags=("odd" if i % 2 else "even",),
                              values=(i + 1, l["url"], when))

    def _track_mouse(self):
        try:
            x, y = self.msc.position
            self.mouse_pos.set(f"Mouse/finger now at X {int(x)}, Y {int(y)}")
        except Exception:
            pass
        self.root.after(150, self._track_mouse)

    @staticmethod
    def _sel(tv):
        s = tv.selection()
        return int(s[0]) if s else None

    # ---------------------------------------------------------- steps
    def next_ui_size(self):
        """Small -> Medium -> Large: rebuild the window at the new size."""
        if self.running():
            return
        names = list(SIZES)
        nxt = names[(names.index(self.ui_size) + 1) % len(names)
                    if self.ui_size in names else 1]
        s = self._state()
        tab = self.nb.index("current")
        global SCALE
        self.ui_size = nxt
        s["ui_size"] = nxt
        SCALE = SIZES[nxt]
        self._rebuild(s, tab)
        self._save_settings()
        self.status.set(f"Size: {nxt}")

    def _sync_loops(self):
        if hasattr(self, "loops") and 0 <= self.cur < len(self.seqs):
            self.seqs[self.cur]["loops"] = self.loops.get()
        return self.seqs

    def _update_seq_btn(self):
        if hasattr(self, "seq_btn"):
            sq = self.seqs[self.cur]
            self.seq_btn.config(text=f"📂  {sq['name']}   "
                                f"({len(sq['steps'])} steps)   ▾")

    def _then_changed(self, save=True):
        if getattr(self, "_switching", False) or not hasattr(self,
                                                             "then_row"):
            return
        sq = self.seqs[self.cur]
        sq["then"] = {"Next sequence": "next",
                      "Go to sequence": "goto",
                      "Open project": "project"}.get(self.then_var.get(),
                                                     "stop")
        sq["then_seq"] = self.then_seq.get()
        sq["then_project"] = self.then_proj.get()
        if sq["then"] == "goto":
            self.then_row.pack(fill="x", pady=(4, 0))
        else:
            self.then_row.pack_forget()
        if sq["then"] == "project":
            self.proj_row.pack(fill="x", pady=(4, 0))
        else:
            self.proj_row.pack_forget()
        if save:
            self._save_settings()

    def switch_seq(self, i, save=True):
        if 0 <= self.cur < len(self.seqs):
            self._sync_loops()
        self.cur = i
        self.steps = self.seqs[i]["steps"]
        if hasattr(self, "loops"):
            self.loops.set(str(self.seqs[i].get("loops", "0")))
        if hasattr(self, "then_var"):
            self._switching = True
            self.then_var.set({"next": "Next sequence",
                               "goto": "Go to sequence",
                               "project": "Open project"}.get(
                self.seqs[i].get("then"), "Stop"))
            self.then_seq.set(self.seqs[i].get("then_seq", ""))
            self.then_proj.set(self.seqs[i].get("then_project", ""))
            self._switching = False
            self._then_changed(save=False)
        if hasattr(self, "stree"):
            self._refresh_steps()
        self._update_seq_btn()
        self._update_start_text()
        if save:
            self._save_settings()

    def open_seq_list(self):
        if self.running():
            return
        i = SeqListDialog(self).run()
        if i is not None and 0 <= i < len(self.seqs):
            if i != self.cur:
                self.switch_seq(i)
        self._update_seq_btn()
        if self.args.quit_after_pick:
            self.close()

    def new_seq(self):
        if self.running():
            return
        names = {s["name"].lower() for s in self.seqs}
        n = len(self.seqs) + 1
        while f"sequence {n}" in names:
            n += 1
        name = NameDialog(self.root, "New sequence", f"Sequence {n}").run()
        if name:
            self.seqs.append({"name": name, "loops": "0", "steps": []})
            self.switch_seq(len(self.seqs) - 1)
            self.status.set(f"New sequence '{name}' - now add steps")

    # ---------------------------------------------------------- recorder
    def start_recording(self):
        if self.running() or getattr(self, "recording", False):
            return
        self.recording = True
        self.rec_events = []
        self.rec_lock = threading.Lock()
        self.rec_mods = set()
        self.rec_ignored = 0
        self.rec_rect = None
        self.rec_listeners = []
        self.rec_keep = tk.BooleanVar(value=True)
        self.root.withdraw()

        BG = "#3b0d0d"
        w = self.rec_win = tk.Toplevel(self.root)
        w.overrideredirect(True)
        w.attributes("-topmost", True)
        w.configure(bg=BG)
        hd = tk.Label(w, text="⠿  ⏺ RECORDING", bg=BG, fg="#ff8a80",
                      font=(FONT, sz(13), "bold"), anchor="w")
        hd.pack(fill="x", padx=10, pady=(8, 0))
        self.rec_count = tk.Label(w, text="Do your clicks and typing now…",
                                  bg=BG, fg="white", font=(FONT, sz(11)),
                                  anchor="w", justify="left",
                                  wraplength=sz(260))
        self.rec_count.pack(fill="x", padx=10, pady=(2, 6))
        Toggle(w, "Keep my waits", self.rec_keep).pack(fill="x", padx=8)
        br = tk.Frame(w, bg=BG)
        br.pack(fill="x", padx=8, pady=8)
        big_button(br, "■  STOP", lambda: self.stop_recording(True),
                   bg=GREEN, abg=GREEN_A, size=14, pady=10
                   ).pack(side="left", fill="x", expand=True, padx=(0, 6))
        big_button(br, "✖ Cancel", lambda: self.stop_recording(False),
                   bg=GREY, abg="#a5b4c8", size=12, pady=10
                   ).pack(side="left")
        tk.Label(w, text="F8 = stop", bg=BG, fg="#ffab91",
                 font=(FONT, sz(9))).pack(pady=(0, 6))
        w.update_idletasks()
        W = max(sz(290), w.winfo_reqwidth())
        w.geometry(f"{W}x{w.winfo_reqheight()}"
                   f"+{self.root.winfo_screenwidth() - W - 16}+16")

        def press(e):
            w._dx, w._dy = e.x_root - w.winfo_x(), e.y_root - w.winfo_y()

        def drag(e):
            w.geometry(f"+{e.x_root - w._dx}+{e.y_root - w._dy}")

        for wd in (hd, self.rec_count):
            wd.bind("<ButtonPress-1>", press)
            wd.bind("<B1-Motion>", drag)
        self.root.after(400, self._rec_begin)
        self.root.after(200, self._rec_tick)

    def _rec_begin(self):
        if not getattr(self, "recording", False):
            return
        self.rec_t0 = time.perf_counter()
        ml = mouse.Listener(on_click=self._rec_click)
        kl = keyboard.Listener(on_press=self._rec_press,
                               on_release=self._rec_release)
        for l in (ml, kl):
            l.daemon = True
            l.start()
        self.rec_listeners = [ml, kl]

    def _rec_tick(self):
        if not getattr(self, "recording", False) or not self.rec_win:
            return
        try:
            w = self.rec_win
            x, y = w.winfo_rootx(), w.winfo_rooty()
            self.rec_rect = (x - 2, y - 2, x + w.winfo_width() + 2,
                             y + w.winfo_height() + 2)
            with self.rec_lock:
                ev = list(self.rec_events)
            c = sum(e["k"] == "click" for e in ev)
            k = sum(e["k"] == "key" for e in ev)
            ch = sum(e["k"] == "char" for e in ev)
            self.rec_count.config(
                text=f"🖱 {c} clicks   ⌨ {k} keys   ✍ {ch} letters"
                     + (f"\n({self.rec_ignored} unsupported keys skipped)"
                        if self.rec_ignored else ""))
        except tk.TclError:
            return
        self.root.after(200, self._rec_tick)

    def _rec_add(self, ev):
        ev["t"] = time.perf_counter()
        with self.rec_lock:
            self.rec_events.append(ev)

    def _rec_click(self, x, y, button, pressed):
        if not pressed or not getattr(self, "recording", False):
            return
        r = self.rec_rect
        if r and r[0] <= x <= r[2] and r[1] <= y <= r[3]:
            return                         # a tap on the recorder itself
        self._rec_add({"k": "click", "x": int(x), "y": int(y),
                       "b": "Right" if button == Button.right else "Left"})

    def _rec_press(self, key):
        if not getattr(self, "recording", False):
            return False
        if key == Key.f8:
            self.q.put(("rec_stop", None))
            return
        if key in (Key.ctrl, Key.ctrl_l, Key.ctrl_r):
            self.rec_mods.add("ctrl")
            return
        if key in (Key.alt, Key.alt_l, Key.alt_r, Key.alt_gr):
            self.rec_mods.add("alt")
            return
        if key in (Key.shift, Key.shift_l, Key.shift_r, Key.caps_lock,
                   Key.cmd, Key.cmd_l, Key.cmd_r):
            return
        vk = getattr(key, "vk", None)
        ch = getattr(key, "char", None)
        if "ctrl" in self.rec_mods:
            if key == Key.tab:
                self._rec_add({"k": "key", "name": "Ctrl+Tab (next tab)"})
            elif vk == 0x57 or (ch and ch.lower() in ("w", "\x17")):
                self._rec_add({"k": "key", "name": "Ctrl+W (close tab)"})
            else:
                self.rec_ignored += 1
            return
        if "alt" in self.rec_mods:
            if key == Key.tab:
                self._rec_add({"k": "key", "name": "Alt+Tab (switch app)"})
            else:
                self.rec_ignored += 1
            return
        if key == Key.space:
            self._rec_add({"k": "char", "c": " "})
        elif key == Key.backspace:
            self._rec_add({"k": "bs"})
        elif key in REC_KEYS:
            self._rec_add({"k": "key", "name": REC_KEYS[key]})
        elif ch and ch.isprintable():
            self._rec_add({"k": "char", "c": ch})
        else:
            self.rec_ignored += 1

    def _rec_release(self, key):
        if key in (Key.ctrl, Key.ctrl_l, Key.ctrl_r):
            self.rec_mods.discard("ctrl")
        elif key in (Key.alt, Key.alt_l, Key.alt_r, Key.alt_gr):
            self.rec_mods.discard("alt")

    def _rec_build(self, events, keep):
        """Turn recorded events into steps."""
        raw = []                     # each: {"t0", "t1", "step"}
        for e in events:
            last = raw[-1] if raw else None
            t = e["t"]
            if e["k"] == "click":
                ls = last["step"] if last else None
                if (ls and ls["type"] == "click" and e["b"] == "Left"
                        and ls["button"] == "Left" and t - last["t1"] <= 0.45
                        and abs(ls["x"] - e["x"]) <= 6
                        and abs(ls["y"] - e["y"]) <= 6
                        and not last.get("dbl")):
                    ls["button"] = "Double"
                    last["dbl"] = True
                    last["t1"] = t
                    continue
                raw.append({"t0": t, "t1": t, "step": {
                    "type": "click", "x": e["x"], "y": e["y"],
                    "button": e["b"], "times": 1, "tmin": 0.5, "tmax": 1}})
            elif e["k"] == "char":
                if (last and last["step"]["type"] == "paste"
                        and not last["step"].get("enter")
                        and t - last["t1"] <= 2.0):
                    last["step"]["text"] += e["c"]
                    last["t1"] = t
                else:
                    raw.append({"t0": t, "t1": t, "step": {
                        "type": "paste", "source": "fixed", "text": e["c"],
                        "click_first": False, "how": "type",
                        "enter": False, "name": "typed text"}})
            elif e["k"] == "bs":
                if (last and last["step"]["type"] == "paste"
                        and last["step"]["text"]
                        and not last["step"].get("enter")):
                    last["step"]["text"] = last["step"]["text"][:-1]
                    last["t1"] = t
                    if not last["step"]["text"]:
                        raw.pop()
                else:
                    raw.append({"t0": t, "t1": t, "step": {
                        "type": "key", "key": "Backspace", "times": 1,
                        "tmin": 0.5, "tmax": 1}})
            elif e["k"] == "key":
                if (e["name"] == "Enter" and last
                        and last["step"]["type"] == "paste"
                        and not last["step"].get("enter")
                        and t - last["t1"] <= 2.0):
                    last["step"]["enter"] = True
                    last["t1"] = t
                    continue
                raw.append({"t0": t, "t1": t, "step": {
                    "type": "key", "key": e["name"], "times": 1,
                    "tmin": 0.5, "tmax": 1}})
        steps = []
        for i, r in enumerate(raw):
            st = r["step"]
            st.setdefault("name", "")
            st["run"] = "every"
            if i + 1 < len(raw):
                gap = max(0.0, raw[i + 1]["t0"] - r["t1"])
                gap = round(gap, 1) if keep else 0.3
            else:
                gap = 0.0
            st["amin"] = st["amax"] = gap
            steps.append(st)
        return steps

    def stop_recording(self, keep_result=True):
        if not getattr(self, "recording", False):
            return
        self.recording = False
        for l in self.rec_listeners:
            try:
                l.stop()
            except Exception:
                pass
        with self.rec_lock:
            events = list(self.rec_events)
        keep = bool(self.rec_keep.get())
        try:
            self.rec_win.destroy()
        except Exception:
            pass
        self.rec_win = None
        self.rec_rect = None
        self._show_main()
        if not keep_result:
            self.status.set("Recording cancelled")
            return
        steps = self._rec_build(events, keep)
        if self.args.record_out:
            with open(self.args.record_out, "w", encoding="utf-8") as f:
                json.dump({"loops": 1, "steps": steps}, f, indent=1,
                          ensure_ascii=False)
            self.root.after(200, self.close)
            return
        if not steps:
            self.status.set("Nothing was recorded")
            return
        r = RecordDoneDialog(self.root, steps).run()
        if not r:
            self.status.set("Recording discarded")
            return
        how, name = r
        i = self._sel(self.stree)
        pos = len(self.steps) if i is None else i + 1
        if how == "group":
            self.steps.insert(pos, {"type": "group", "name": name,
                                    "run": "every", "steps": steps,
                                    "times": 1, "tmin": 0.5, "tmax": 1,
                                    "amin": 0, "amax": 1})
            sel = pos
        else:
            for k, st in enumerate(steps):
                self.steps.insert(pos + k, st)
            sel = pos + len(steps) - 1
        self._refresh_steps(select=sel)
        self._save_settings()
        self.status.set(f"Added {len(steps)} recorded steps")

    def add_step(self):
        if self.running():
            return
        base = {"type": "click", "x": 0, "y": 0, "button": "Left",
                "times": 1, "tmin": 0.5, "tmax": 1, "amin": 0, "amax": 2}
        st = StepDialog(self.root, base,
                        [q["name"] for q in self.seqs]).run()
        if st:
            i = self._sel(self.stree)
            pos = len(self.steps) if i is None else i + 1
            self.steps.insert(pos, st)
            self._refresh_steps(select=pos)
            self._save_settings()

    def edit_step(self, i=None):
        if i is None:
            i = self._sel(self.stree)
        if i is None or self.running() or not (0 <= i < len(self.steps)):
            return
        st = StepDialog(self.root, self.steps[i],
                        [q["name"] for q in self.seqs]).run()
        if st:
            self.steps[i] = st
            self._refresh_steps(select=i)
            self._save_settings()
        if self.args.quit_after_pick:
            self.close()

    def delete_step(self):
        i = self._sel(self.stree)
        if i is None or self.running():
            return
        if messagebox.askyesno("Delete", f"Delete step {i + 1}?",
                               parent=self.root):
            del self.steps[i]
            self._refresh_steps(select=min(i, len(self.steps) - 1))
            self._save_settings()

    def move_step(self, d):
        i = self._sel(self.stree)
        if i is None or self.running():
            return
        j = i + d
        if 0 <= j < len(self.steps):
            self.steps[i], self.steps[j] = self.steps[j], self.steps[i]
            self._refresh_steps(select=j)
            self._save_settings()

    def copy_step(self):
        i = self._sel(self.stree)
        if i is None or self.running():
            return
        self.steps.insert(i + 1, dict(self.steps[i]))
        self._refresh_steps(select=i + 1)
        self._save_settings()

    def test_step(self):
        i = self._sel(self.stree)
        if self.running():
            self.status.set("■ KeyPresser is running - press STOP first, "
                            "then ▶ Test")
            self.root.bell()
            return
        if i is None or not (0 <= i < len(self.steps)):
            self.status.set("👆 Click a step in the list first, then ▶ Test")
            self.root.bell()
            return
        st = dict(self.steps[i])
        self.status.set(f"▶ Testing step {i + 1} in 1 s…")
        self.log(f"test step {i + 1} {st.get('type')}")
        if st.get("type") != "wait":
            st["amin"] = st["amax"] = 0
        self._launch(lambda: self.work_sequence(
            {"steps": [st], "loops": 1, "delay": 1}, test=True))

    # ---------------------------------------------------------- points
    def pick_point(self):
        if self.running():
            return

        def done(x, y):
            if x is None:
                self.status.set("Pick cancelled")
            else:
                self.add_point_at(x, y)
            if self.args.quit_after_pick:
                self.close()

        pick_on_screen(self.root, done, hide=(self.root,))

    def add_point_here(self):
        if self.running():
            return
        x, y = self.msc.position
        self.add_point_at(x, y)

    def add_point_at(self, x, y):
        a, b = sorted((fnum(self.pmin.get(), 10), fnum(self.pmax.get(), 20)))
        self.points.append({"x": int(x), "y": int(y), "min": a, "max": b,
                            "click": "Left"})
        self._refresh_points()
        self._save_settings()
        self.status.set(f"Added point {len(self.points)} at {int(x)}, {int(y)}")

    def edit_point(self):
        i = self._sel(self.tree)
        if i is None or self.running():
            return
        p = PointDialog(self.root, self.points[i]).run()
        if p:
            self.points[i] = p
            self._refresh_points()
            self._save_settings()

    def delete_point(self):
        i = self._sel(self.tree)
        if i is None or self.running():
            return
        del self.points[i]
        self._refresh_points()
        self._save_settings()

    def test_point(self):
        i = self._sel(self.tree)
        if i is None or self.running():
            return
        p = self.points[i]
        self.do_click(p["x"], p["y"], p.get("click", "Left"),
                      self.restore.get())

    # ---------------------------------------------------------- links
    def add_link(self):
        if self.running():
            return
        l = LinkDialog(self.root, {"url": "", "mode": "once", "min": 30,
                                   "max": 60}).run()
        if l:
            self.links.append(l)
            self._refresh_links()
            self._save_settings()

    def edit_link(self):
        i = self._sel(self.ltree)
        if i is None or self.running():
            return
        l = LinkDialog(self.root, self.links[i]).run()
        if l:
            self.links[i] = l
            self._refresh_links()
            self._save_settings()

    def delete_link(self):
        i = self._sel(self.ltree)
        if i is None or self.running():
            return
        del self.links[i]
        self._refresh_links()
        self._save_settings()

    def test_link(self):
        i = self._sel(self.ltree)
        if i is not None:
            open_link(self.links[i]["url"], self.links[i])

    def choose_key(self):
        k = KeyChooser(self.root, self.key.get()).run()
        if k:
            self.key.set(k)
            self._save_settings()

    # ---------------------------------------------------------- actions
    def do_click(self, x, y, kind, restore):
        """Click at x, y. If the small Stop window is in the way, hide it
        for a moment."""
        self.gate()
        r = self.mini_rect
        covered = r and r[0] <= x <= r[2] and r[1] <= y <= r[3]
        if covered:
            self.q.put(("mini_hide", None))
            time.sleep(0.25)
        old = self.msc.position
        self.msc.position = (x, y)
        time.sleep(0.05)
        if kind == "Right":
            self.msc.click(Button.right, 1)
        elif kind == "Double":
            self.msc.click(Button.left, 2)
        else:
            self.msc.click(Button.left, 1)
        if restore:
            time.sleep(0.05)
            self.msc.position = old
        if covered:
            time.sleep(0.1)
            self.q.put(("mini_show", None))

    def paste_text(self, text, how="paste"):
        """Put text where the cursor is: clipboard + Ctrl+V, or typed."""
        self.gate()
        if not text:
            return
        self.sending = True
        try:
            if how == "type":
                self.kbc.type(text)
            else:
                set_clipboard_text(text)
                time.sleep(0.05)
                with self.kbc.pressed(Key.ctrl):
                    self.kbc.press("v")
                    self.kbc.release("v")
                time.sleep(0.15)
        finally:
            time.sleep(0.02)
            self.sending = False

    def read_at(self, x, y, aw, ah, method, want=None):
        """Read screen text, hiding the floating window if it's in the
        way. Returns (text, source, error)."""
        r = self.mini_rect
        covered = r and not (x + aw / 2 < r[0] or x - aw / 2 > r[2] or
                             y + ah / 2 < r[1] or y - ah / 2 > r[3])
        if covered:
            self.q.put(("mini_hide", None))
            time.sleep(0.3)
        try:
            return read_screen_text(method, x, y, aw, ah, want=want)
        finally:
            if covered:
                self.q.put(("mini_show", None))

    def press_key(self, name):
        try:
            keys = parse_keys(name)
        except ValueError:
            keys = (Key.right,)
        self.gate()
        self.sending = True
        try:
            for k in keys:
                self.kbc.press(k)
                time.sleep(0.02)
            time.sleep(0.03)
            for k in reversed(keys):
                self.kbc.release(k)
                time.sleep(0.01)
        finally:
            time.sleep(0.02)
            self.sending = False

    def log(self, text):
        self.q.put(("log", text))

    # ---------------------------------------------------------- hotkeys
    def _on_key(self, key):
        if getattr(self, "recording", False):
            return                       # the recorder handles keys itself
        if key == Key.f8:
            self.q.put(("toggle", None))
        elif key == Key.f9:
            self.q.put(("pause", None))
        elif key == Key.f7:
            self.q.put(("addpoint", None))
        elif key == Key.esc and not self.sending:
            self.q.put(("stop", None))

    # ---------------------------------------------------------- run
    def running(self):
        return self.worker is not None and self.worker.is_alive()

    def toggle(self):
        if self.running():
            self.stop.set()
        else:
            self.start()

    def start(self):
        if self.running():
            return
        self.rjump, self.rset = None, []
        delay = max(0, int(fnum(self.delay.get(), 3)))
        if self.mode() == "sequence":
            if not self.steps:
                self.status.set("Add at least one step first")
                return
            self._sync_loops()
            cfg = {"seqs": json.loads(json.dumps(self.seqs)),
                   "cur": self.cur, "delay": delay,
                   "gvars": dict(self.gvars), "pvars": dict(self.pvars)}
            target = lambda: self.work_sequence(cfg)
        else:
            kmin, kmax = sorted((max(0, fnum(self.kmin.get())),
                                 max(0, fnum(self.kmax.get(), 2))))
            cfg = {"key_on": self.key_on.get(), "key": self.key.get(),
                   "kmin": kmin, "kmax": kmax,
                   "limit": max(0, int(fnum(self.limit.get()))),
                   "delay": delay,
                   "points": ([dict(p) for p in self.points]
                              if self.points_on.get() else []),
                   "links": ([dict(l) for l in self.links]
                             if self.links_on.get() else []),
                   "restore": self.restore.get(),
                   "run_for": self.args.run_for}
            if not cfg["key_on"] and not cfg["points"] and not cfg["links"]:
                self.status.set("Turn on the key, or add a click point "
                                "or link")
                return
            target = lambda: self.work_timers(cfg)
        self._save_settings()
        self._launch(target)

    def _launch(self, target):
        if getattr(self, "sched", None):
            self.sched = None                # started now: timer not needed
            self._save_settings()
            self._sched_win()
        self.root.after(50, self._awake)
        self.stop.clear()
        self.pause.clear()
        self.paused_total = 0.0
        self.live = {"v0": self.vnow(), "cd": None, "read": None,
                     "step": "", "desc": "",
                     "counts": {"click": 0, "key": 0, "link": 0, "read": 0}}
        self.pause_btn.pack(side="left", padx=(6, 0))
        self._draw_pause_btns()
        self.worker = threading.Thread(target=target, daemon=True)
        self.worker.start()
        self.start_btn.config(text="■  STOP", bg=RED, activebackground=RED_A)
        quiet = time.time() - getattr(self, "_remote_run_t", 0) < 60
        self._remote_run_t = 0
        # after the run, show the app again only if it was open before
        if not getattr(self, "_chain_quiet", False):
            self._restore_main = self._main_visible()
        self._chain_quiet = False
        self._quiet_run = quiet
        if self.hide.get() or quiet:
            self.show_mini()

    # floating mini Stop window --------------------------------------
    def show_mini(self):
        self.root.withdraw()
        BG, PANEL, SUB = "#1f2a30", "#2b3a42", "#9fb3bf"
        m = self.mini = tk.Toplevel(self.root)
        m.overrideredirect(True)
        m.attributes("-topmost", True)
        m.configure(bg=BG)
        W = sz(320)
        wrap = W - sz(24)

        def L(master, text="", size=10, fg="white", bold=False, bg=BG,
              **kw):
            return tk.Label(master, text=text, bg=bg, fg=fg, anchor="w",
                            justify="left", wraplength=wrap,
                            font=(FONT, sz(size), "bold" if bold else
                                  "normal"), **kw)

        # header: drag handle, elapsed time, collapse
        hd = tk.Frame(m, bg=BG)
        hd.pack(fill="x", padx=8, pady=(6, 0))
        handle = L(hd, "⠿  KeyPresser", 10, SUB, True)
        handle.pack(side="left")
        tk.Button(hd, text="▸" if self.mini_compact else "▾",
                  command=self._toggle_mini_detail, bg=BG, fg=SUB, bd=0,
                  activebackground=PANEL, activeforeground="white",
                  font=(FONT, sz(13), "bold"), padx=sz(8), cursor="hand2"
                  ).pack(side="right")
        self.mi_elapsed = L(hd, "⏱ 0:00", 10, SUB)
        self.mi_elapsed.pack(side="right", padx=(0, 6))
        self.mi_toggle = hd.winfo_children()[1]

        self.mini_status = L(m, "Starting...", 10, "white")
        self.mini_status.pack(fill="x", padx=10, pady=(2, 4))

        # details
        d = self.mi_detail = tk.Frame(m, bg=BG)
        self.mi_step = L(d, "", 11, "white", True)
        self.mi_step.pack(fill="x", padx=10)
        self.mi_desc = L(d, "", 10, SUB)
        self.mi_desc.pack(fill="x", padx=10)

        cd = tk.Frame(d, bg=PANEL)
        cd.pack(fill="x", padx=8, pady=(6, 0))
        top = tk.Frame(cd, bg=PANEL)
        top.pack(fill="x", padx=8, pady=(6, 0))
        self.mi_cd_what = L(top, "⏳ —", 10, SUB, bg=PANEL)
        self.mi_cd_what.config(wraplength=wrap - sz(90))
        self.mi_cd_what.pack(side="left")
        self.mi_cd_num = tk.Label(top, text="", bg=PANEL, fg="#ffd54f",
                                  font=(FONT, sz(20), "bold"))
        self.mi_cd_num.pack(side="right")
        self.mi_bar = tk.Canvas(cd, height=sz(7), bg="#7c3aed",
                                highlightthickness=0, width=W - sz(32))
        self.mi_bar.pack(fill="x", padx=8, pady=(2, 8))

        rd = self.mi_read_box = tk.Frame(d, bg=PANEL)
        rd.pack(fill="x", padx=8, pady=(6, 0))
        rt = tk.Frame(rd, bg=PANEL)
        rt.pack(fill="x", padx=8, pady=(6, 0))
        L(rt, "🔍 Last read", 10, SUB, True, bg=PANEL).pack(side="left")
        self.mi_read_ago = L(rt, "", 9, SUB, bg=PANEL)
        self.mi_read_ago.pack(side="right")
        self.mi_read_text = L(rd, "— nothing read yet —", 11, "#fff59d",
                              bg=PANEL)
        self.mi_read_text.pack(fill="x", padx=8)
        self.mi_read_rule = L(rd, "", 10, SUB, bg=PANEL)
        self.mi_read_rule.pack(fill="x", padx=8)
        self.mi_read_res = L(rd, "", 11, "white", True, bg=PANEL)
        self.mi_read_res.pack(fill="x", padx=8, pady=(0, 6))

        self.mi_counts = L(d, "", 10, SUB)
        self.mi_counts.pack(fill="x", padx=10, pady=(6, 0))
        if not self.mini_compact:
            d.pack(fill="x")

        br = self.mi_buttons = tk.Frame(m, bg=BG)
        br.pack(fill="x", padx=8, pady=8)
        pb = big_button(br, "⏸  PAUSE", self.toggle_pause, bg="#f97316",
                        abg="#fb923c", size=14, padx=10, pady=11)
        pb.pack(side="left", fill="x", expand=True, padx=(0, 6))
        self.pause_btns.append(pb)
        big_button(br, "■  STOP", self.stop.set, bg=RED, abg=RED_A,
                   size=14, padx=10, pady=11).pack(side="left", fill="x",
                                                   expand=True)
        self._draw_pause_btns()
        m.update_idletasks()
        m.geometry(f"{W}x{m.winfo_reqheight()}"
                   f"+{self.root.winfo_screenwidth() - W - 16}+16")
        self._refresh_mini()

        def press(e):
            m._dx, m._dy = e.x_root - m.winfo_x(), e.y_root - m.winfo_y()

        def drag(e):
            m.geometry(f"+{e.x_root - m._dx}+{e.y_root - m._dy}")
            self._update_mini_rect()

        for wdg in (handle, hd, self.mini_status, self.mi_step,
                    self.mi_desc, self.mi_elapsed):
            wdg.bind("<ButtonPress-1>", press)
            wdg.bind("<B1-Motion>", drag)
        m.after(100, self._update_mini_rect)

    def _toggle_mini_detail(self):
        if not self.mini:
            return
        self.mini_compact = not self.mini_compact
        if self.mini_compact:
            self.mi_detail.pack_forget()
        else:
            self.mi_detail.pack(fill="x", after=self.mini_status)
        self.mi_toggle.config(text="▸" if self.mini_compact else "▾")
        self._fit_mini()

    def _fit_mini(self):
        m = self.mini
        if not m:
            return
        m.update_idletasks()
        m.geometry(f"{m.winfo_width()}x{m.winfo_reqheight()}"
                   f"+{m.winfo_x()}+{m.winfo_y()}")
        self._update_mini_rect()

    def _refresh_mini(self):
        """Fill the floating window from self.live (called on updates)."""
        if not self.mini:
            return
        lv = self.live
        try:
            self.mi_step.config(text=lv.get("step", ""))
            self.mi_desc.config(text=lv.get("desc", ""))
            c = lv.get("counts", {})
            self.mi_counts.config(
                text=f"🖱 {c.get('click', 0)}   ⌨ {c.get('key', 0)}   "
                     f"🔗 {c.get('link', 0)}   🔍 {c.get('read', 0)}   "
                     f"📋 {c.get('paste', 0)}" + self._vars_text("\n📥 "))
            r = lv.get("read")
            if r:
                src = {"uia": "Windows text", "ocr": "OCR"}.get(r["src"],
                                                                r["src"])
                txt = r["text"] or "(no text found)"
                lim = 600 if str(r.get("rule", "")).startswith("AI") else 90
                if len(txt) > lim:                 # 🤖 AI replies: show more
                    txt = txt[:lim] + "…"
                self.mi_read_text.config(
                    text=f"\u201c{txt}\u201d" + (f"   [{src}]" if src else ""))
                self.mi_read_rule.config(text=f"Rule: {r['rule']}")
                if r.get("final"):
                    self.mi_read_res.config(
                        text=("✔ match" if r["ok"] else "✖ no match")
                        + f"  →  {r['action']}",
                        fg="#81c784" if r["ok"] else "#e57373")
                else:
                    self.mi_read_res.config(
                        text=("✔ match" if r["ok"] else "✖ not yet")
                        + "  ·  checking…", fg="#ffd54f")
        except tk.TclError:
            pass
        self._fit_mini()

    def _live_tick(self):
        """10x per second: countdown, elapsed time, 'x s ago'."""
        try:
            if self.running() and self.live:
                lv = self.live
                now = self.vnow()
                el = max(0, now - lv.get("v0", now))
                h, rem = divmod(int(el), 3600)
                el_txt = (f"{h}:{rem // 60:02d}:{rem % 60:02d}" if h
                          else f"{rem // 60}:{rem % 60:02d}")
                cd = lv.get("cd")
                paused = self.pause.is_set()
                if cd:
                    end, total, what = cd
                    left = max(0.0, end - now)
                    num = (f"{int(left // 60)}:{int(left % 60):02d}"
                           if left >= 60 else f"{left:.1f}")
                    frac = (left / total) if total > 0 else 0
                else:
                    what, num, frac = "working…", "", 0
                if paused:
                    what = "⏸ paused · " + what
                if self.mini:
                    self.mi_elapsed.config(text=f"⏱ {el_txt}")
                    self.mi_cd_what.config(text=f"⏳ {what}")
                    self.mi_cd_num.config(text=num)
                    bw = self.mi_bar.winfo_width()
                    self.mi_bar.delete("all")
                    if frac > 0:
                        self.mi_bar.create_rectangle(
                            0, 0, int(bw * frac), sz(8),
                            fill="#ffb300" if not paused else "#90a4ae",
                            width=0)
                    r = lv.get("read")
                    if r:
                        ago = max(0, int(now - r["t"]))
                        self.mi_read_ago.config(
                            text="just now" if ago < 2 else f"{ago}s ago")
                else:
                    extra = f"   ⏳ {what} {num}s" if num else ""
                    self.count_var.set(self._counts_text() + extra)
        except tk.TclError:
            pass
        self.root.after(100, self._live_tick)

    def _counts_text(self):
        c = self.live.get("counts", {}) if self.live else {}
        return (f"Clicks: {c.get('click', 0)} · Keys: {c.get('key', 0)} · "
                f"Links: {c.get('link', 0)} · Reads: {c.get('read', 0)}"
                + self._vars_text(" · "))

    def _vars_text(self, prefix):
        v = self.live.get("vars") if self.live else None
        if not v:
            return ""
        return prefix + ", ".join(f"{k} = {fmt(x)}" for k, x in v.items())

    def _update_mini_rect(self):
        m = self.mini
        if m:
            m.update_idletasks()
            x, y = m.winfo_rootx(), m.winfo_rooty()
            self.mini_rect = (x - 2, y - 2, x + m.winfo_width() + 2,
                              y + m.winfo_height() + 2)

    def close_mini(self):
        if self.mini:
            try:
                self.mini.destroy()
            except Exception:
                pass
            self.mini = None
            self.mini_rect = None
            if getattr(self, "_restore_main", True):
                self._show_main()        # it was open before the run

    # timing helpers ---------------------------------------------------
    def vnow(self):
        """Clock that stands still while paused."""
        now = time.perf_counter()
        p = self.paused_total
        if self.pause.is_set():
            p += now - self.pause_started
        return now - p

    def gate(self):
        """Block here while paused."""
        while self.pause.is_set() and not self.stop.is_set():
            time.sleep(0.05)

    def wait_until(self, t):
        while not self.stop.is_set():
            if self.rjump:
                return True                     # remote skip / jump
            if self.pause.is_set():
                time.sleep(0.05)
                continue
            left = t - self.vnow()
            if left <= 0:
                return True
            time.sleep(min(left, 0.01))
        return False

    def wait(self, secs, what=None):
        secs = max(0.0, secs)
        if what and secs >= 0.15:
            self.q.put(("cd", (self.vnow() + secs, secs, what)))
            ok = self.wait_until(self.vnow() + secs)
            self.q.put(("cd", None))
            return ok
        return self.wait_until(self.vnow() + secs)

    def toggle_pause(self):
        if not self.running():
            return
        if self.pause.is_set():
            self.paused_total += time.perf_counter() - self.pause_started
            self.pause.clear()
            msg = "▶ Resumed"
        else:
            self.pause_started = time.perf_counter()
            self.pause.set()
            msg = "⏸ Paused - tap Resume to continue"
        self.status.set(msg)
        if self.mini:
            self.mini_status.config(text=msg)
        self._draw_pause_btns()

    def _draw_pause_btns(self):
        paused = self.pause.is_set()
        for b in list(self.pause_btns):
            try:
                b.config(text="▶  RESUME" if paused else "⏸  PAUSE",
                         bg=GREEN if paused else "#f97316",
                         activebackground=GREEN_A if paused else "#fb923c")
            except Exception:
                self.pause_btns.remove(b)

    def countdown(self, n):
        if n > 0:
            self.q.put(("cd", (self.vnow() + n, n, "Starting – switch to "
                                                   "your window")))
        for s in range(n, 0, -1):
            self.q.put(("status", f"Starting in {s}..."))
            if not self.wait(1):
                self.q.put(("cd", None))
                return False
        self.q.put(("cd", None))
        return True

    # sequence worker ----------------------------------------------------
    def work_sequence(self, cfg, test=False):
        """Run a sequence; Read steps or 'When finished' can switch to
        another sequence. Group steps run their own sub-steps."""
        if "seqs" in cfg:
            seqs, cur = cfg["seqs"], cfg["cur"]
        else:
            seqs = [{"name": "Test", "steps": cfg["steps"],
                     "loops": cfg["loops"]}]
            cur = 0
        n = {"click": 0, "key": 0, "link": 0, "read": 0, "paste": 0}
        if not self.countdown(cfg["delay"]):
            self.q.put(("finished", "Stopped"))
            return
        ctx = {"seqs": seqs, "cur": cur, "n": n, "test": test,
               "vars": start_vars(cfg.get("gvars"), cfg.get("pvars")),
               "raw": dict(cfg.get("gvars") or {}, **(cfg.get("pvars") or {})),
               "stop_reason": "", "loop": 0, "total": "", "sname": ""}
        switched = False
        while not self.stop.is_set():
            sq = seqs[ctx["cur"]]
            steps = sq["steps"]
            loops = max(0, int(fnum(sq.get("loops", 0))))
            ctx["sname"] = sq["name"]
            if switched:
                self.log(f"seq 0 0 switch {sq['name']}")
            switched = True
            if not test:
                self.q.put(("seqswitch", ctx["cur"]))
            jump = None                  # sequence index to switch to
            loop = 0
            every = any(st.get("run") != "once" for st in steps)
            while (loops == 0 or loop < loops) and not self.stop.is_set() \
                    and steps and jump is None:
                if loop >= 1 and not every:
                    break      # only "once" steps: nothing left to repeat
                loop += 1
                ctx["loop"] = loop
                ctx["vars"]["loop"] = loop
                PICKED.clear()
                ctx["total"] = "∞" if loops == 0 else loops
                sig = self.exec_steps(steps, ctx, "")
                if isinstance(sig, tuple) and sig[0] == "project":
                    ctx["next_project"] = sig[1]
                    ctx["stop_reason"] = f"opening project \u201c{sig[1]}\u201d"
                    jump = "PROJECT"
                elif isinstance(sig, tuple):           # ("seq", index)
                    jump = sig[1]
            if self.stop.is_set() or jump == "PROJECT":
                break
            if jump is None:
                then = sq.get("then", "stop")
                if then in ("next", "goto"):
                    jump = self._target_seq(seqs, then, sq.get("then_seq"),
                                            ctx["cur"])
                    if jump is None:
                        ctx["stop_reason"] = ("last sequence" if then ==
                                              "next" else "sequence not found")
                        break
                elif then == "project" and sq.get("then_project") \
                        and not test:
                    ctx["next_project"] = sq["then_project"]
                    ctx["stop_reason"] = ("opening project "
                                          f"\u201c{sq['then_project']}\u201d")
                    break
                else:
                    break
            if test:
                break
            ctx["cur"] = jump
            self.wait(0.05)
        done = (f"{n['click']} clicks, {n['key']} key presses, "
                f"{n['link']} links, {n['read']} reads")
        if n.get("paste"):
            done += f", {n['paste']} pastes"
        if ctx["stop_reason"] and (not test or self.stop.is_set()):
            done += f" ({ctx['stop_reason']})"     # why it stopped
        if ctx.get("next_project") and not self.stop.is_set():
            self.log(f"project next {ctx['next_project']}")
            self.q.put(("chain", ctx["next_project"]))
        self.q.put(("finished", ("Stopped · " if self.stop.is_set()
                                 else "Done · ") + done))

    @staticmethod
    def _target_seq(seqs, kind, name, here):
        """index to switch to, or None (= stop)"""
        if kind == "next":
            return here + 1 if here + 1 < len(seqs) else None
        if kind == "goto":
            for k, sq in enumerate(seqs):
                if sq["name"].lower() == (name or "").lower():
                    return k
        return None

    def do_count(self, st, ctx, steps, i, nxt, label, sid, prefix):
        """Count step: get a number, save it, use it, then check it."""
        n, loop = ctx["n"], ctx["loop"]
        name = st.get("save_as") or "count"
        limit = fnum(st.get("timeout", 0))
        end = self.vnow() + limit
        value, ms = None, []
        while not self.stop.is_set():
            self.gate()
            x0, y0, w, h = find_area(st)
            r = self.mini_rect
            covered = r and (st.get("whole", True) or not (
                x0 + w < r[0] or x0 > r[2] or y0 + h < r[1] or y0 > r[3]))
            if covered:
                self.q.put(("mini_hide", None))
                time.sleep(0.3)
            try:
                value, ms, src, err = count_on_screen(st)
            finally:
                if covered:
                    self.q.put(("mini_show", None))
            if value is not None and (st.get("by") == "read" or value > 0
                                      or self.vnow() >= end):
                break
            if self.vnow() >= end:
                break
            self.wait(min(0.7, max(0.0, end - self.vnow())),
                      f"looking for \u201c{st.get('keyword', '')}\u201d")
        n["read"] += 1
        if value is not None:
            ctx["vars"][name] = value
            self.q.put(("live", {"vars": dict(ctx["vars"])}))
        self.log(f"seq {loop} {sid} count {name} "
                 f"{fmt(value) if value is not None else 'none'}")
        if self.stop.is_set():
            return "stop", None, nxt
        # ---- use it
        use = st.get("use", "save")
        if use in ("step", "seq") and value is not None:
            expr = st.get("use_n") or name
            try:
                times = max(0, int(math.floor(calc_formula(expr, ctx["vars"]))))
            except Exception as e:
                return self._halt(ctx, f"step {sid}: {e}"), None, nxt
            self.log(f"seq {loop} {sid} use {use} {expr}={times}")
            if use == "step":
                j = int(st.get("use_step", 1)) - 1
                if not (0 <= j < len(steps)) or j == i:
                    return self._halt(ctx, f"step {sid}: step number "
                                           f"{j + 1} can't be used"), None, nxt
                for k in range(times):
                    if self.stop.is_set():
                        break
                    self.q.put(("status", f"{label} · running step {j + 1} "
                                          f"({k + 1}/{times})"))
                    sub = self.exec_steps([steps[j]], ctx, f"{prefix}{j + 1}/")
                    if sub == "stop" or isinstance(sub, tuple):
                        return sub, None, nxt
            else:
                jj = self._target_seq(ctx["seqs"], "goto", st.get("use_seq"),
                                      ctx["cur"])
                if jj is None:
                    return self._halt(ctx, "sequence not found"), None, nxt
                for k in range(times):
                    if self.stop.is_set():
                        break
                    self.q.put(("status", f"{label} · running "
                                          f"\u201c{st.get('use_seq')}\u201d "
                                          f"({k + 1}/{times})"))
                    sub = self.call_seq(jj, ctx, once=True)
                    if sub:
                        return sub, None, nxt
        # ---- check
        op = st.get("op", "any")
        if value is None:
            ok = False
        elif op == "any":
            ok = True
        else:
            num = fnum(st.get("num", 0))
            ok = {"=": value == num, ">": value > num, "<": value < num,
                  "≥": value >= num, "≤": value <= num}.get(op, False)
        rule = ("" if op == "any" else f" · check {name} {op} "
                                       f"{fmt(st.get('num', 0))}")
        self.q.put(("read", {
            "text": f"{name} = {fmt(value) if value is not None else '—'}"
                    + (f"  ({len(ms)} found)" if st.get("by") != "read" else ""),
            "src": "", "ok": ok, "rule": f"🔢 count{rule}", "final": True,
            "action": action_text(st, ok)}))
        self.q.put(("count", n))
        return self._branch(st, ok, ctx, steps, nxt, "Count")

    def call_seq(self, j, ctx, once=False):
        """Run sequence j (its own repeat count, forever = once), then come
        back. Returns None to continue, or 'stop' / ('seq', i)."""
        depth = ctx.get("depth", 0)
        if depth >= 10:
            return self._halt(ctx, "too many sequences calling each other")
        saved = {k: ctx[k] for k in ("cur", "sname", "loop", "total")}
        sq = ctx["seqs"][j]
        loops = max(0, int(fnum(sq.get("loops", 1))))
        loops = 1 if once else (loops or 1)
        ctx.update(cur=j, sname=sq["name"], depth=depth + 1)
        self.log(f"seq 0 0 call {sq['name']}")
        if not ctx["test"]:
            self.q.put(("seqswitch", j))
        sig = None
        for lp in range(1, loops + 1):
            if self.stop.is_set():
                break
            ctx["loop"], ctx["total"] = lp, loops
            ctx["vars"]["loop"] = lp
            PICKED.clear()
            sig = self.exec_steps(sq["steps"], ctx, "")
            if sig == "nextloop":
                sig = None
                continue
            if sig:
                break
        ctx.update(saved)
        ctx["depth"] = depth
        if sig or self.stop.is_set():
            return sig or "stop"
        self.log(f"seq 0 0 return {saved['sname']}")
        if not ctx["test"]:
            self.q.put(("seqswitch", saved["cur"]))
        return None

    def step_pic(self, label, ok=True):
        """📷 Send a small picture of the screen to the server for the
        step-pictures timeline (in the background, never slows the run)."""
        mode = REMOTE.get("steppics", "off")
        rc = getattr(self, "remote", None)
        if mode == "off" or not (REMOTE["on"] and rc and rc.connected):
            return
        if mode == "fail" and ok:
            return
        if getattr(self, "_pic_busy", False):
            return                               # one at a time
        self._pic_busy = True
        proj = getattr(self, "project", "")

        def work():
            import urllib.parse as _up
            try:
                img, _ = screen_jpeg(960, 55)
                q = _up.urlencode({"label": label[:200], "ok": int(bool(ok)),
                                   "project": proj})
                _rhttp("POST", "/api/steppic?" + q, raw=img, timeout=30,
                       ctype="image/jpeg")
            except Exception as e:
                self.log(f"step picture not sent: {e}")
            finally:
                self._pic_busy = False
        threading.Thread(target=work, daemon=True).start()

    @staticmethod
    def _made_vars(ctx):
        """Names that steps fill in (AI reply, Read/Count 'save as',
        Set) - a {name} of these still empty means something failed."""
        if "_made" in ctx:
            return ctx["_made"]
        out = {"reply"}

        def walk(L):
            for st in L or []:
                t = st.get("type")
                if t == "ai":
                    out.add(st.get("save_as") or "reply")
                elif t in ("read", "count") and st.get("save_as"):
                    out.add(st["save_as"])
                elif t == "count":
                    out.add("count")
                elif t == "set" and st.get("var"):
                    out.add(st["var"])
                walk(st.get("steps"))
        for sq in ctx.get("seqs") or []:
            walk(sq.get("steps"))
        ctx["_made"] = out
        return out

    def _halt(self, ctx, reason):
        self.step_pic(f"⛔ {ctx.get('_label', '')} · {reason}", False)
        ctx["stop_reason"] = reason
        self.stop.set()
        return "stop"

    def exec_steps(self, steps, ctx, prefix):
        """Run a list of steps (the sequence, or a group's sub-steps).
        Returns None (finished), 'nextloop', ('seq', index) or 'stop'."""
        n, loop = ctx["n"], ctx["loop"]
        i = 0
        while i < len(steps) and not self.stop.is_set():
            while self.rset:                     # remote: set a variable
                nm_, v_ = self.rset.pop(0)
                ctx["vars"][nm_] = var_num(v_)
                ctx["raw"][nm_] = v_
                self.q.put(("live", {"vars": dict(ctx["vars"])}))
            rj = self.rjump
            if rj:
                if rj[0] == "skip_step":
                    self.rjump = None
                elif prefix:
                    return "rjump"
                else:
                    self.rjump = None
                    if rj[0] == "next_loop":
                        return "nextloop"
                    i = max(0, min(len(steps) - 1, rj[1] - 1))
                    self.log(f"seq {ctx['loop']} remote goto {i + 1}")
            spent = 0.0          # time a step already used of its wait
            st0 = steps[i]
            if st0.get("type") == "link" and re.search(
                    r"\{|%7B", str(st0.get("url", "")), re.I):
                # a saved list = ALL its words (vars holds only the one
                # picked for this loop; raw holds the whole list)
                lv = dict(ctx["vars"])
                for k_, r_ in ctx["raw"].items():
                    if re.search(r"[\n,;|]", str(r_ or "")):
                        lv[k_] = r_
                st0 = dict(st0, url=gmail_lists(st0["url"], lv))
            st = resolve_vars(st0, ctx["vars"])
            nxt = i + 1
            sid = f"{prefix}{i + 1}"
            if not ctx["test"] and not prefix:
                self.q.put(("highlight", i))
            if st.get("run") == "once" and loop > 1:
                i = nxt
                continue
            nm = st.get("name") or ""
            label = (f"{ctx['sname']} · loop {loop}/{ctx['total']} · step "
                     f"{sid}" + (f" · {nm}" if nm else ""))
            self.q.put(("status", label))
            ctx["_label"], ctx["_ok"] = label, None
            self.q.put(("live", {
                "step": f"📂 {ctx['sname']}  ·  Loop {loop}/{ctx['total']}  ·  "
                        f"Step {sid}" + (f"  ·  {nm}" if nm else ""),
                "desc": describe(st)}))
            t = st.get("type")
            if st.get("times_expr"):
                try:
                    times = int(math.floor(calc_formula(
                        st["times_expr"], ctx["vars"])))
                except Exception as e:
                    return self._halt(ctx, f"step {sid}: {e}")
                self.log(f"seq {loop} {sid} times {st['times_expr']}={times}")
                self.q.put(("status", f"{label} · × {st['times_expr']} = "
                                      f"{max(0, times)}"))
                times = max(0, times)
            else:
                times = max(1, int(st.get("times", 1)))
            sig = None
            if t in ("click", "key"):
                for k in range(times):
                    if self.stop.is_set():
                        break
                    if t == "click":
                        self.do_click(st["x"], st["y"],
                                      st.get("button", "Left"), True)
                        n["click"] += 1
                        self.log(f"seq {loop} {sid} click {st['x']} {st['y']}")
                    else:
                        self.press_key(st.get("key"))
                        n["key"] += 1
                        self.log(f"seq {loop} {sid} key {st.get('key')}")
                    self.q.put(("count", n))
                    if k < times - 1:
                        self.wait(random.uniform(st.get("tmin", 0),
                                                 st.get("tmax", 0)),
                                  f"gap before "
                                  f"{'click' if t == 'click' else 'key'}"
                                  f" {k + 2} of {times}")
            elif t == "group":
                accs = st.get("accounts") or [None]
                gch = fnum(st.get("chance", 100), 100)
                if gch < 100 and random.uniform(0, 100) >= gch:
                    accs = []                         # 🎲 not this time
                    self.log(f"seq {loop} {sid} group skip {fmt(gch)}")
                    self.q.put(("status", f"{label} · 🎲 group skipped "
                                          f"this time ({fmt(gch)}% chance) "
                                          f"→ next step"))
                prev_acct = ctx.get("acct")
                for ai, acc in enumerate(accs):
                    if self.stop.is_set() or sig:
                        break
                    if acc is not None:
                        ctx["acct"] = acc
                        self.log(f"seq {loop} {sid} account {ai + 1}/"
                                 f"{len(accs)} {account_text(acc)}")
                        self.q.put(("status", f"{label} · 👥 account "
                                              f"{ai + 1}/{len(accs)}: "
                                              f"{account_text(acc)}"))
                        self.q.put(("live", {
                            "step": f"📂 {ctx['sname']}  ·  Step {sid}  ·  "
                                    f"👥 Account {ai + 1}/{len(accs)}",
                            "desc": account_text(acc)}))
                    fe = st.get("foreach", "")
                    vals = (var_values(ctx["raw"].get(fe, ""))
                            if fe and fe in ctx["raw"] else [None])
                    old_v = ctx["vars"].get(fe)
                    for vi, val in enumerate(vals):
                        if self.stop.is_set() or sig:
                            break
                        if val is not None:
                            ctx["vars"][fe] = var_num(val)
                            ctx["vars"]["index"] = vi + 1
                            self.log(f"seq {loop} {sid} foreach {fe}={val} "
                                     f"{vi + 1}/{len(vals)}")
                            self.q.put(("live", {
                                "vars": dict(ctx["vars"]),
                                "step": f"📂 {ctx['sname']}  ·  Step {sid}  ·"
                                        f"  🔁 {fe} = {val}  "
                                        f"({vi + 1}/{len(vals)})"}))
                            if vi:
                                self.wait(random.uniform(st.get("tmin", 0),
                                                         st.get("tmax", 0)),
                                          f"gap before {fe} = {val}")
                        for k in range(times):
                            if self.stop.is_set():
                                break
                            ctx["vars"]["rep"] = k + 1
                            self.log(f"seq {loop} {sid} group {k + 1}/"
                                     f"{times}")
                            sig = self.exec_steps(st.get("steps", []), ctx,
                                                  f"{sid}.")
                            if sig:
                                break
                            if k < times - 1:
                                self.wait(random.uniform(st.get("tmin", 0),
                                                         st.get("tmax", 0)),
                                          f"gap before group repeat {k + 2} "
                                          f"of {times}")
                    if fe and vals != [None]:
                        if old_v is None:
                            ctx["vars"].pop(fe, None)
                        else:
                            ctx["vars"][fe] = old_v
                    if acc is not None and st.get("acc_close") \
                            and not self.stop.is_set():
                        self.gate()
                        self.press_key("Ctrl+Shift+W (close window)")
                        self.log(f"seq {loop} {sid} closewindow")
                        self.wait(1.0, "closing window")
                    if acc is not None and ai < len(accs) - 1 and not sig:
                        self.wait(random.uniform(st.get("tmin", 0),
                                                 st.get("tmax", 0)),
                                  f"gap before account {ai + 2} of "
                                  f"{len(accs)}")
                ctx["acct"] = prev_acct
            elif t == "link":
                self.gate()
                url, opts = st["url"], st
                acc = ctx.get("acct")
                if acc:
                    url = set_gmail_account(url, acc.get("gmail"))
                    url = (url.replace("{account}", str(acc.get("gmail", "")))
                           .replace("{profile}",
                                    acc.get("profile_name", "")))
                    if acc.get("browser"):
                        opts = dict(st, browser=acc["browser"],
                                    profile_dir=acc.get("profile_dir", ""),
                                    profile_name=acc.get("profile_name", ""))
                _pd = profile_dir_for(opts.get("browser", ""),
                                      opts.get("profile_dir"))
                t_open = time.time()
                ev = open_link(url, opts)
                n["link"] += 1
                self.log(f"seq {loop} {sid} link {url}"
                         + (f" profile {_pd}" if _pd else "")
                         + (f" browser {opts.get('browser')}"
                            if opts.get("browser") else ""))
                self.q.put(("count", n))
                if ev is not None:
                    ev.wait(max(0.5, min(6.0, fnum(st.get("amax", 2), 2))))
                spent = time.time() - t_open
            elif t == "paste":
                out, why, rtext = None, "", ""
                if st.get("source") == "ocr":
                    self.gate()
                    mode = st.get("pmode", "contains")
                    pairs = st.get("pairs", [])
                    rtext, src, err = self.read_at(
                        st.get("x", 0), st.get("y", 0),
                        fnum(st.get("aw", 300)), fnum(st.get("ah", 60)),
                        st.get("method", "auto"),
                        want=lambda tx: any(pair_matches(mode, pr["find"], tx)
                                            for pr in pairs))
                    hit = next((pr for pr in pairs
                                if pair_matches(mode, pr["find"], rtext)),
                               None)
                    n["read"] += 1
                    if hit:
                        out = hit["paste"]
                    elif st.get("nomatch") == "stop":
                        why = "no pair matched → stop"
                    elif st.get("nomatch") == "skip":
                        why = "no pair matched → skip"
                    else:
                        out = st.get("default", "")
                    self.q.put(("read", {
                        "text": rtext, "src": src, "ok": bool(hit),
                        "rule": f"{len(pairs)} pair(s), {mode}",
                        "final": True,
                        "action": (f"paste \u201c"
                                   f"{fill_placeholders(out, rtext, ctx['vars'])[:30]}"
                                   f"\u201d" if out is not None else why)}))
                else:
                    out = st.get("text", "")
                if out is not None:
                    out = fill_placeholders(out, rtext, ctx["vars"])
                    empty = [m.group(1) for m in _PH_RE.finditer(out)
                             if m.group(1) in self._made_vars(ctx)]
                    if empty:
                        # never paste "{reply}" as text: the step that
                        # makes it gave nothing (or has not run yet)
                        nm_ = empty[0]
                        la = getattr(self, "last_ai", None) or {}
                        why_ = ""
                        if la.get("var") == nm_ and not la.get("ok"):
                            why_ = (" - the 🤖 AI step before made no reply"
                                    + (f" ({la['err']})" if la.get("err")
                                       else ""))
                        elif ctx.get("test"):
                            why_ = (" - ▶ Test runs only this step; run the "
                                    "step that makes it first (or the whole "
                                    "sequence)")
                        self.log(f"seq {loop} {sid} paste empty {nm_}")
                        return self._halt(
                            ctx, f"step {sid}: {{{nm_}}} has no text yet, so "
                            f"nothing was pasted{why_}")
                    if st.get("click_first"):
                        self.do_click(st.get("cx", 0), st.get("cy", 0),
                                      "Left", True)
                        time.sleep(0.15)
                    self.paste_text(out, st.get("how", "paste"))
                    if st.get("enter"):
                        self.press_key("Enter")
                    n["paste"] += 1
                    self.log(f"seq {loop} {sid} paste {out!r}")
                else:
                    self.log(f"seq {loop} {sid} pastenone "
                             f"{st.get('nomatch')}")
                self.q.put(("count", n))
                if out is None and st.get("nomatch") == "stop":
                    return self._halt(ctx, "Paste step: no pair matched")
            elif t == "read":
                ok, text, src = self.do_read(st, label)
                n["read"] += 1
                if st.get("save_as"):
                    val = number_from(st, text)
                    if val is not None:
                        ctx["vars"][st["save_as"]] = val
                        self.log(f"seq {loop} {sid} save {st['save_as']} {val}")
                        self.q.put(("live", {"vars": dict(ctx["vars"])}))
                self.q.put(("count", n))
                self.q.put(("read", {
                    "text": text, "src": src, "ok": ok,
                    "rule": rule_text(st), "final": True,
                    "action": action_text(st, ok)}))
                self.log(f"seq {loop} {sid} read "
                         f"{'match' if ok else 'nomatch'} {text!r}")
                short = (text[:40] + "…") if len(text) > 40 else text
                self.q.put(("status", f"{label} · read \u201c{short}\u201d → "
                                      f"{'✔' if ok else '✖'} "
                                      f"{action_text(st, ok)}"))
                ret, sig, nxt = self._branch(st, ok, ctx, steps, nxt, "Read")
                if ret:
                    return ret
            elif t == "ai":
                rmode = st.get("ready_mode", "fallback") if (
                    st.get("ready") or st.get("ready_default")) else None
                self.q.put(("status", f"{label} · 🤖 reading"
                                      + ("" if rmode == "only" else
                                         " & asking Gemini") + "…"))
                out, err, how, text = "", "", "Gemini", None
                try:
                    if st.get("ai_src", "box") != "text":
                        self.q.put(("mini_hide", None))
                        time.sleep(0.3)
                    try:
                        text = ai_source_text(st, ctx["vars"])
                    finally:
                        if st.get("ai_src", "box") != "text":
                            self.q.put(("mini_show", None))
                    self.gate()
                    if rmode in ("first", "only"):
                        out, how = ready_pick(st, text)
                        if not out and rmode == "only":
                            err = "no ready reply matched"
                    if not out and rmode != "only":
                        how = "Gemini"
                        out = ai_reply(text, st.get("prompt"),
                                       int(fnum(st.get("min_words", 10), 10)),
                                       st.get("model"))
                except Exception as e:
                    err = str(e)
                if not out and rmode == "fallback" and text is not None:
                    out, how = ready_pick(st, text)       # AI failed
                    if out:
                        self.log(f"seq {loop} {sid} ai failed ({err}) - "
                                 f"using {how}")
                ok = bool(out)
                nm_ = st.get("save_as", "reply")
                if ok:
                    ctx["vars"][nm_] = out
                    ctx["raw"][nm_] = out
                    self.log(f"seq {loop} {sid} ai ok {nm_} "
                             f"{len(out.split())} words ({how})")
                else:
                    self.log(f"seq {loop} {sid} ai fail {err}")
                    # don't keep the reply to an older mail
                    ctx["vars"].pop(nm_, None)
                    ctx["raw"].pop(nm_, None)
                self.q.put(("live", {"vars": dict(ctx["vars"])}))
                self.q.put(("ai", {"text": out if ok else "", "ok": ok,
                                   "var": nm_, "how": how if ok else "",
                                   "err": "" if ok else str(err),
                                   "mail": (text or "")[:3000],
                                   "time": time.time()}))
                self.q.put(("read", {
                    "text": (f"{'🤖' if how == 'Gemini' else '💬'} "
                             f"{out[:600]}" if ok else f"✖ {err}"),
                    "src": how if ok else "Gemini", "ok": ok,
                    "rule": f"AI → {{{nm_}}}", "final": True,
                    "action": action_text(st, ok)}))
                self.q.put(("status", f"{label} · "
                                      + (f"🤖 {{{nm_}}} = {len(out.split())}"
                                         f" words" if ok else f"✖ {err}")
                                      + f" → {action_text(st, ok)}"))
                ret, sig, nxt = self._branch(st, ok, ctx, steps, nxt, "AI")
                if ret:
                    return ret
            elif t == "if":
                nm_ = st.get("var", "")
                cur_v = ctx["vars"].get(nm_, "")
                if st.get("op") == IF_CHANCE:            # 🎲 random yes/no
                    ok = random.uniform(0, 100) < fnum(st.get("value"), 50)
                    nm_, cur_v = "🎲", f"{st.get('value')}%"
                else:
                    ok = if_check(cur_v, st.get("op", "="),
                                  st.get("value", ""))
                self.log(f"seq {loop} {sid} if {nm_}={fmt(cur_v) if cur_v != '' else ''} "
                         f"{st.get('op')} {st.get('value')} "
                         f"{'yes' if ok else 'no'}")
                self.q.put(("status", f"{label} · 🔀 {nm_} = "
                                      f"{fmt(cur_v) if cur_v != '' else '(empty)'}"
                                      f" → {'✔' if ok else '✖'} "
                                      f"{action_text(st, ok)}"))
                ret, sig, nxt = self._branch(st, ok, ctx, steps, nxt, "If")
                if ret:
                    return ret
            elif t == "set":
                nm_ = st.get("var", "")
                raw_v = steps[i].get("value", "")      # unfilled: {x} -> live
                v_in = st.get("value", "") if st.get("op_set", "=") == "=" \
                    else raw_v
                try:
                    newv = set_var_value(st.get("op_set", "="), v_in,
                                         ctx["vars"].get(nm_, 0),
                                         ctx["vars"])
                except Exception as e:
                    newv = None
                    self.log(f"seq {loop} {sid} set {nm_} error {e}")
                    self.q.put(("status", f"{label} · ✖ {e}"))
                if newv is not None and nm_:
                    ctx["vars"][nm_] = newv
                    if len(var_values(ctx["raw"].get(nm_, ""))) < 2:
                        ctx["raw"][nm_] = str(newv)
                    self.log(f"seq {loop} {sid} set {nm_}={fmt(newv)}")
                    self.q.put(("live", {"vars": dict(ctx["vars"])}))
                    self.q.put(("status", f"{label} · 🧮 {nm_} = "
                                          f"{fmt(newv)}"))
                    if st.get("keep") and not ctx["test"]:
                        self.q.put(("keepvar", (nm_, newv)))
            elif t == "count":
                ret, sig, nxt = self.do_count(st, ctx, steps, i, nxt, label,
                                              sid, prefix)
                if ret:
                    return ret
            elif t == "find":
                target, ms, src = self.do_find(st, label)
                ok = target is not None
                n["read"] += 1
                ch_ = fnum(st.get("chance", 100), 100)
                if ok and ch_ < 100 and random.uniform(0, 100) >= ch_:
                    self.log(f"seq {loop} {sid} find skip {fmt(ch_)} "
                             f"{target['text']!r}")
                    self.q.put(("read", {
                        "text": f"{len(ms)} found · 🎲 not clicked this time",
                        "src": src, "ok": True, "rule": find_rule_text(st),
                        "final": True, "action": "next step"}))
                    self.q.put(("status", f"{label} · ✔ found · 🎲 not "
                                          f"clicked this time ({fmt(ch_)}% "
                                          f"chance) → next step"))
                    ok = None
                if ok:
                    l_, t_, r_, b_ = target["rect"]
                    cx = int((l_ + r_) / 2) + int(fnum(st.get("dx", 0)))
                    cy = int((t_ + b_) / 2) + int(fnum(st.get("dy", 0)))
                    if st.get("button") != "None":      # None = just check
                        self.do_click(cx, cy, st.get("button", "Left"), True)
                        n["click"] += 1
                    self.log(f"seq {loop} {sid} find found {cx} {cy} "
                             f"{target['text']!r}")
                elif ok is not None:
                    self.log(f"seq {loop} {sid} find notfound {len(ms)}")
                self.q.put(("count", n))
                if ok is not None:
                    self.q.put(("read", {
                        "text": (f"{len(ms)} found · clicked "
                                 f"#{ms.index(target) + 1} \u201c"
                                 f"{target['text'][:40]}\u201d" if ok else
                                 f"not found ({len(ms)} matches)"),
                        "src": src, "ok": ok, "rule": find_rule_text(st),
                        "final": True, "action": action_text(st, ok)}))
                    self.q.put(("status", f"{label} · "
                                          f"{'✔ clicked' if ok else '✖ not found'}"
                                          f" → {action_text(st, ok)}"))
                    ret, sig, nxt = self._branch(st, ok, ctx, steps, nxt,
                                                 "Find")
                    if ret:
                        return ret
            if self.stop.is_set():
                return "stop"
            gap = random.uniform(st.get("amin", 0), st.get("amax", 0))
            gap = max(0.0, gap - spent)
            if gap > 0:
                self.q.put(("status", f"{label} · waiting {gap:.1f}s"))
                self.wait(gap, "wait before next step")
            if REMOTE.get("steppics") == "every" and not ctx["test"]:
                ok_ = ctx.get("_ok")
                self.step_pic(("✔ " if ok_ else "✖ " if ok_ is False else "")
                              + ctx.get("_label", label), ok_ is not False)
            if sig == "rjump" and not prefix:
                continue                         # handled at the loop top
            if sig:
                return sig
            i = nxt
        return "stop" if self.stop.is_set() else None

    def apply_set(self, ctx, nm_, op, value, why=""):
        try:
            newv = set_var_value(op, value, ctx["vars"].get(nm_, 0),
                                 ctx["vars"])
        except Exception as e:
            self.log(f"set {nm_} error {e}")
            self.q.put(("status", f"✖ {nm_}: {e}"))
            return None
        ctx["vars"][nm_] = newv
        if len(var_values(ctx["raw"].get(nm_, ""))) < 2:
            ctx["raw"][nm_] = str(newv)
        self.log(f"seq {ctx.get('loop', 0)} branch set {nm_}={fmt(newv)}")
        self.q.put(("live", {"vars": dict(ctx["vars"])}))
        self.q.put(("status", f"{why}🧮 {nm_} = {fmt(newv)}"))
        return newv

    def _branch(self, st, ok, ctx, steps, nxt, who):
        """Apply a Read / Find result. Returns (ret, sig, nxt): if ret is
        set, the step list must return it right away."""
        ctx["_ok"] = bool(ok)
        if not ok and REMOTE.get("steppics") == "fail":
            self.step_pic(f"✖ {ctx.get('_label', '')} · {who}: "
                          + {"Read": "no match", "Find": "not found",
                             "Count": "check failed", "AI": "no reply",
                             "If": "no"}.get(who, "no"), False)
        sp = st.get("yes_set" if ok else "no_set")
        if sp and sp.get("var"):
            self.apply_set(ctx, sp["var"], sp.get("op", "="),
                           sp.get("value", ""), f"{who} → ")
        act = st.get("on_yes" if ok else "on_no", "Continue")
        sel_seq = st.get("yes_seq" if ok else "no_seq")
        if act == "Stop":
            return self._halt(ctx, f"stopped by {who} step"), None, nxt
        if act == "Next loop":
            return None, "nextloop", nxt
        if act == "Go to step":
            tgt = int(st.get("yes_step" if ok else "no_step", 1))
            return None, None, min(max(1, tgt), len(steps)) - 1
        if act in ("Next sequence", "Go to sequence"):
            j = self._target_seq(ctx["seqs"],
                                 "next" if act == "Next sequence" else "goto",
                                 sel_seq, ctx["cur"])
            if j is None:
                return self._halt(ctx, "no next sequence"
                                  if act == "Next sequence"
                                  else "sequence not found"), None, nxt
            return None, ("seq", j), nxt
        if act == "Open project":
            pj = st.get("yes_project" if ok else "no_project")
            if not pj or ctx["test"]:
                return self._halt(ctx, "no project chosen"), None, nxt
            return ("project", pj), None, nxt
        if act == "Run sequence & return":
            j = self._target_seq(ctx["seqs"], "goto", sel_seq, ctx["cur"])
            if j is None:
                return self._halt(ctx, "sequence not found"), None, nxt
            sub = self.call_seq(j, ctx)
            if sub:
                return sub, None, nxt
        return None, None, nxt

    def find_now(self, st):
        """find_targets, hiding the floating window while searching."""
        x0, y0, w, h = find_area(st)
        r = self.mini_rect
        covered = r and (st.get("whole", True) or not (
            x0 + w < r[0] or x0 > r[2] or y0 + h < r[1] or y0 > r[3]))
        if covered:
            self.q.put(("mini_hide", None))
            time.sleep(0.3)
        try:
            return find_targets(st)
        finally:
            if covered:
                self.q.put(("mini_show", None))

    def do_find(self, st, label):
        """Search until found or the time limit passes."""
        limit = fnum(st.get("timeout", 0))
        end = self.vnow() + limit
        target, ms, src = None, [], ""
        if limit > 0:
            self.q.put(("cd", (end, limit, "looking for the 🖼 picture"
                               if st.get("look") == "picture" else
                               f"looking for \u201c{st.get('keyword', '')}"
                               f"\u201d")))
        while not self.stop.is_set():
            self.gate()
            target, ms, src, err = self.find_now(st)
            if err and not ms:
                self.q.put(("status", f"{label} · find: {err[:80]}"))
            self.q.put(("read", {
                "text": f"{len(ms)} found", "src": src,
                "ok": target is not None, "rule": find_rule_text(st),
                "final": False, "action": ""}))
            if target is not None or self.vnow() >= end:
                break
            self.wait(min(0.7, max(0.0, end - self.vnow())))
        if limit > 0:
            self.q.put(("cd", None))
        return target, ms, src

    def do_read(self, st, label):
        """Read text for a Read step; keep checking until it matches or
        the time limit passes. Returns (matched, text)."""
        limit = fnum(st.get("timeout", 0))
        end = self.vnow() + limit
        text, src = "", ""
        if limit > 0:
            self.q.put(("cd", (end, limit, "checking text until it "
                                           "matches")))
        while not self.stop.is_set():
            self.gate()
            x, y = st["x"], st["y"]
            aw, ah = fnum(st.get("aw", 300)), fnum(st.get("ah", 60))
            r = self.mini_rect
            covered = r and not (x + aw / 2 < r[0] or x - aw / 2 > r[2] or
                                 y + ah / 2 < r[1] or y - ah / 2 > r[3])
            if covered:
                self.q.put(("mini_hide", None))
                time.sleep(0.3)
            text, src, err = read_screen_text(
                st.get("method", "auto"), x, y, aw, ah,
                want=lambda tx: text_matches(st, tx))
            if covered:
                self.q.put(("mini_show", None))
            if err and not text:
                self.q.put(("status", f"{label} · read error: {err[:80]}"))
            ok = text_matches(st, text)
            self.q.put(("read", {"text": text, "src": src, "ok": ok,
                                 "rule": rule_text(st), "final": False,
                                 "action": ""}))
            if ok or self.vnow() >= end:
                if limit > 0:
                    self.q.put(("cd", None))
                return ok, text, src
            self.q.put(("status", f"{label} · waiting for text..."))
            self.wait(min(0.7, max(0.0, end - self.vnow())))
        self.q.put(("cd", None))
        return False, text, src

    # timers worker -------------------------------------------------------
    def work_timers(self, cfg):
        if not self.countdown(cfg["delay"]):
            self.q.put(("finished", "Stopped"))
            return
        start = self.vnow()
        deadline = start + cfg["run_for"] if cfg["run_for"] else None
        tasks = []
        if cfg["key_on"]:
            tasks.append({"kind": "key", "next": start})
        for i, p in enumerate(cfg["points"]):
            tasks.append({"kind": "point", "i": i, "p": p,
                          "next": start + random.uniform(p["min"], p["max"])})
        for i, l in enumerate(cfg["links"]):
            tasks.append({"kind": "link", "i": i, "l": l, "next": start})
        n = {"click": 0, "key": 0, "link": 0}
        self.q.put(("status", "Running timers..."))
        while tasks and not self.stop.is_set():
            t = min(tasks, key=lambda x: x["next"])
            if deadline and t["next"] > deadline:
                self.wait_until(deadline)
                break
            what = {"key": "next key press", "link": "next link",
                    "point": f"next click (point {t.get('i', 0) + 1})"}[t["kind"]]
            left = t["next"] - self.vnow()
            if left > 0.15:
                self.q.put(("cd", (t["next"], left, what)))
            if not self.wait_until(t["next"]):
                break
            self.q.put(("cd", None))
            if t["kind"] == "key":
                self.press_key(cfg["key"])
                n["key"] += 1
                self.log(f"key {n['key']}")
                if cfg["limit"] and n["key"] >= cfg["limit"]:
                    tasks.remove(t)
                else:
                    t["next"] = self.vnow() + random.uniform(
                        cfg["kmin"], cfg["kmax"])
            elif t["kind"] == "link":
                l = t["l"]
                self.gate()
                open_link(l["url"], l)
                n["link"] += 1
                self.log(f"link {t['i'] + 1} {l['url']}")
                if l["mode"] == "once":
                    tasks.remove(t)
                else:
                    t["next"] = self.vnow() + random.uniform(
                        l["min"], l["max"])
            else:
                p = t["p"]
                self.do_click(p["x"], p["y"], p.get("click", "Left"),
                              cfg["restore"])
                n["click"] += 1
                self.log(f"click {t['i'] + 1} {p['x']} {p['y']}")
                t["next"] = self.vnow() + random.uniform(p["min"],
                                                                 p["max"])
            self.q.put(("count", n))
        done = (f"{n['key']} key presses, {n['click']} clicks, "
                f"{n['link']} links")
        self.q.put(("finished", ("Stopped · " if self.stop.is_set()
                                 else "Done · ") + done))

    # ---------------------------------------------------------- main loop
    def poll(self):
        try:
            while True:
                msg, val = self.q.get_nowait()
                if msg == "toggle":
                    self.toggle()
                elif msg == "show_window":
                    self.show_window()
                elif msg == "addpoint":
                    self.add_point_here()
                elif msg == "stop":
                    self.stop.set()
                elif msg == "status":
                    rp = getattr(self, "report", None)
                    if rp is not None and val and (not rp["did"] or
                                                   rp["did"][-1] != val) \
                            and len(rp["did"]) < 300:
                        rp["did"].append(str(val)[:600])
                    self.status.set(val)
                    if self.mini:
                        self.mini_status.config(text=val)
                elif msg == "highlight":
                    self._hl = val
                    if str(val) in self.stree.get_children():
                        self.stree.selection_set(str(val))
                        self.stree.see(str(val))
                elif msg == "count":
                    if self.live is not None:
                        self.live["counts"] = dict(val)
                    self.count_var.set(self._counts_text())
                    self._refresh_mini()
                elif msg == "rec_stop":
                    self.stop_recording(True)
                elif msg == "seqswitch":
                    if 0 <= val < len(self.seqs) and val != self.cur:
                        self.switch_seq(val, save=False)
                elif msg == "live":
                    rp = getattr(self, "report", None)
                    if rp is not None and "vars" in val:
                        rp["vars"] = dict(val["vars"])
                    self.live.update(val)
                    self._refresh_mini()
                elif msg == "cd":
                    self.live["cd"] = val
                elif msg == "ai":
                    self.last_ai = val            # 🤖 shown on the server
                    if self.remote:
                        self.remote.wake.set()     # tell the server now
                elif msg == "read":
                    rp = getattr(self, "report", None)
                    if rp is not None and val.get("final") and \
                            len(rp["reads"]) < 60:
                        rp["reads"].append({
                            "text": str(val.get("text", ""))[:8000],
                            "ok": val.get("ok"), "src": val.get("src", ""),
                            "rule": val.get("rule", ""),
                            "action": val.get("action", "")})
                    val["t"] = self.vnow()
                    self.live["read"] = val
                    self._refresh_mini()
                elif msg == "mini_hide" and self.mini:
                    self.mini.withdraw()
                elif msg == "mini_show" and self.mini:
                    self.mini.deiconify()
                elif msg == "log":
                    if self.logfile:
                        self.logfile.write(f"{time.time():.3f} {val}\n")
                        self.logfile.flush()
                elif msg == "pause":
                    self.toggle_pause()
                elif msg == "chain":
                    self._chain = val
                elif msg == "keepvar":
                    nm_, v_ = val
                    tgt = (self.gvars if nm_ in self.gvars and
                           nm_ not in self.pvars else self.pvars)
                    tgt[nm_] = fmt(v_) if not isinstance(v_, str) else v_
                    APP_VARS[nm_] = tgt[nm_]
                    self._save_settings()
                elif msg == "finished":
                    self.root.after(300, self._awake)
                    rp, self.report = getattr(self, "report", None), None
                    if rp is not None:
                        self._send_report(rp, val)
                    self.pause.clear()
                    self.pause_btn.pack_forget()
                    self.close_mini()
                    self.status.set(val)
                    self._update_start_text()
                    self.start_btn.config(bg=GREEN, activebackground=GREEN_A)
                    nxt, self._chain = getattr(self, "_chain", None), None
                    if nxt and getattr(self, "_quiet_run", False):
                        self._remote_run_t = time.time()   # next one quiet too
                        self._chain_quiet = True
                    if nxt:
                        self.status.set(f"{val}  →  opening project "
                                        f"\u201c{nxt}\u201d…")
                        self.root.after(1500, lambda n=nxt:
                                        self._chain_to(n))
                        continue
                    if self.args.quit_when_done:
                        self.close()
                        return
        except queue.Empty:
            pass
        if not self.running() and self.start_btn["bg"] == RED:
            self._update_start_text()
        self.root.after(50, self.poll)

    def close(self):
        self.stop.set()
        if getattr(self, "no_save", False):          # a file was replaced
            self.args.no_settings = True
        try:
            if self.webui:
                self.webui.close_window()
        except Exception:
            pass
        if self.args.log_geometry:
            self.log(f"geom_end {self.root.geometry()}")
            if self.logfile:
                self.logfile.write(f"{time.time():.3f} geom_end "
                                   f"{self.root.geometry()}\n")
                self.logfile.flush()
        self._save_settings()
        try:
            self.listener.stop()
        except Exception:
            pass
        if self.logfile:
            self.logfile.close()
            self.logfile = None
        try:
            self.root.destroy()
        except Exception:
            pass


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--mode", choices=["sequence", "timers"], default=None)
    p.add_argument("--seq-file", default="")
    p.add_argument("--project", default="")
    p.add_argument("--open-projects", action="store_true")
    p.add_argument("--quit-soon", type=float, default=0)
    p.add_argument("--seq", default="", help="sequence name to select")
    p.add_argument("--open-seq-list", action="store_true")
    p.add_argument("--show-keyboard", action="store_true")
    p.add_argument("--draw-box-test", action="store_true")
    p.add_argument("--record-test", action="store_true")
    p.add_argument("--record-out", default="")
    p.add_argument("--list-profiles", action="store_true")
    p.add_argument("--zoom", action="store_true")
    p.add_argument("--log-geometry", action="store_true")
    p.add_argument("--pause-at", type=float, default=0)
    p.add_argument("--pause-for", type=float, default=0)
    p.add_argument("--ui-size", choices=list(SIZES), default=None)
    p.add_argument("--key", default=None)
    p.add_argument("--no-key", action="store_true")
    p.add_argument("--min", type=float, default=None)
    p.add_argument("--max", type=float, default=None)
    p.add_argument("--limit", type=int, default=None)
    p.add_argument("--delay", type=int, default=None)
    p.add_argument("--point", action="append", help="X,Y,MIN,MAX")
    p.add_argument("--link", action="append", help="URL or URL|MIN|MAX")
    p.add_argument("--open-picker", action="store_true")
    p.add_argument("--open-step-editor", type=int, default=None)
    p.add_argument("--open-gmail", action="store_true")
    p.add_argument("--open-vars", action="store_true")
    p.add_argument("--gemini-base", default="")
    p.add_argument("--remote-url", default="")
    p.add_argument("--webui", action="store_true")
    p.add_argument("--classic", action="store_true")
    p.add_argument("--self-update", action="store_true")
    p.add_argument("--remote-token", default="")
    p.add_argument("--remote-allow-keys", action="store_true")
    p.add_argument("--gemini-key", default="")
    p.add_argument("--dialog-zoom", action="store_true")
    p.add_argument("--dialog-scroll", type=float, default=None)
    p.add_argument("--open-script", default="")
    p.add_argument("--quit-after-pick", action="store_true")
    p.add_argument("--tab", default="")
    p.add_argument("--run-for", type=float, default=0)
    p.add_argument("--start", action="store_true")
    p.add_argument("--quit-when-done", action="store_true")
    p.add_argument("--no-settings", action="store_true")
    p.add_argument("--log", default="")
    p.add_argument("--background", action="store_true",
                   help="start hidden (Windows start-up)")
    p.add_argument("--set-autostart", choices=["on", "off"], default=None)
    args, _ = p.parse_known_args()
    if args.set_autostart:
        autostart_set(args.set_autostart == "on")
        print("autostart", "on" if autostart_on() else "off")
        return
    # one KeyPresser at a time when you open it normally: a second start
    # just shows the one that is already running
    args.single = all(a == "--background" for a in sys.argv[1:])
    if args.single and instance_ping(b"ping"):
        if os.environ.get("KP_RESTARTED"):
            for _ in range(30):              # the old one is closing
                time.sleep(0.5)
                if not instance_ping(b"ping"):
                    break
        else:
            if not args.background:
                instance_ping(b"show")
            return
    root = tk.Tk()
    global FONT
    try:
        fams = set(tkfont.families(root))
        for f in ("Segoe UI Variable Text", "Segoe UI Variable", "Segoe UI"):
            if f in fams:
                FONT = f
                break
    except Exception:
        pass
    App(root, args)
    root.mainloop()


if __name__ == "__main__":
    main()
