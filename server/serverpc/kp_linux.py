"""☁ Server PC: the real KeyPresser app on Linux (inside Docker, on a
virtual screen). Only the Windows-only parts are swapped: screen capture,
OCR (Tesseract), Chrome, clipboard, start-up. Everything else - every step
type, AI, the server connection, live view - is the PC app itself."""
import os
import subprocess
import sys

os.environ.setdefault("DISPLAY", ":99")
os.environ["KP_SERVERPC"] = "1"
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import KeyPresser as K                                   # noqa: E402
from PIL import Image, ImageGrab                          # noqa: E402

DISP = os.environ["DISPLAY"]
CHROME = os.environ.get("KP_CHROME", "/usr/bin/google-chrome")
DATA = os.environ.get("KP_CHROME_DATA", os.path.join(K.BASE_DIR, "chrome"))
_SIZE = {}


def _grab(x, y, w, h):
    return ImageGrab.grab(bbox=(int(x), int(y), int(x + w), int(y + h)),
                          xdisplay=DISP)


def _grab_bgra(x, y, w, h, scale=1, fast=False):
    im = _grab(x, y, w, h)
    W, H = max(1, int(w * scale)), max(1, int(h * scale))
    if im.size != (W, H):
        im = im.resize((W, H), Image.BILINEAR if fast else Image.LANCZOS)
    return im.convert("RGBA").tobytes("raw", "BGRA"), W, H


def virtual_screen():
    if "s" not in _SIZE:
        _SIZE["s"] = ImageGrab.grab(xdisplay=DISP).size
    w, h = _SIZE["s"]
    return 0, 0, w, h


def _ocr_img(x0, y0, w, h):
    big = max(w, h)
    sc = 2.0 if big * 2 <= 2500 else min(1.0, 2500.0 / big)
    im = _grab(x0, y0, w, h)
    if sc != 1:
        im = im.resize((max(1, int(w * sc)), max(1, int(h * sc))),
                       Image.LANCZOS)
    return im, sc


def _ocr_words(x0, y0, w, h):
    """Tesseract. [(line_text, [(word, (l, t, r, b)), ...])] on screen."""
    import pytesseract
    im, sc = _ocr_img(x0, y0, w, h)
    d = pytesseract.image_to_data(im, lang=os.environ.get("KP_OCR_LANG",
                                                           "eng"),
                                  output_type=pytesseract.Output.DICT)
    lines = {}
    for i, t in enumerate(d["text"]):
        t = (t or "").strip()
        if not t:
            continue
        k = (d["block_num"][i], d["par_num"][i], d["line_num"][i])
        l_ = x0 + d["left"][i] / sc
        t_ = y0 + d["top"][i] / sc
        lines.setdefault(k, []).append(
            (t, (l_, t_, l_ + d["width"][i] / sc, t_ + d["height"][i] / sc)))
    out = []
    for k in sorted(lines):
        ws = sorted(lines[k], key=lambda w_: w_[1][0])
        out.append((" ".join(w_[0] for w_ in ws), ws))
    return out


def _ocr_text(x, y, w, h):
    return "\n".join(t for t, _ in _ocr_words(x, y, w, h)).strip()


def _uia_text(x, y):
    raise RuntimeError("no Windows text on the server PC - OCR is used")


def _uia_find(*a, **k):
    return []


def set_clipboard_text(text):
    subprocess.run(["xclip", "-selection", "clipboard"],
                   input=text.encode("utf-8"), check=True, timeout=5)


# Chrome: real Google Chrome with its own profiles in /data/chrome
K.BROWSERS = {"Chrome": {"exe": [CHROME], "reg": "", "data": DATA,
                         "private": "--incognito"}}
_link_args = K.link_args


def link_args(url, opts):
    opts = dict(opts or {}, browser="Chrome")
    args = _link_args(url, opts) or [CHROME, url]
    # Chrome gets the normal font list (with colour emoji) back
    return ["env", "-u", "FONTCONFIG_FILE"] + args[:1] + [f"--user-data-dir={DATA}", "--no-first-run",
                       "--no-default-browser-check", "--password-store=basic",
                       "--disable-dev-shm-usage", "--no-sandbox",
                       "--test-type"] + args[1:]


_open_link = K.open_link


def open_link(url, opts=None):
    return _open_link(url, dict(opts or {}, browser="Chrome"))


def browser_profiles(name="Chrome"):
    """Server PC profiles: every folder in /data/chrome that Chrome made
    (one per Gmail account, named by you, e.g. "gmail-deepak")."""
    names = {}
    try:
        import json
        with open(os.path.join(DATA, "Local State"), encoding="utf-8") as f:
            cache = json.load(f).get("profile", {}).get("info_cache", {})
        for d, info in cache.items():
            names[d] = info.get("gaia_name") or ""
    except Exception:
        pass
    out = []
    try:
        for d in sorted(os.listdir(DATA)):
            p = os.path.join(DATA, d)
            if d in ("System Profile", "Guest Profile") or \
                    not os.path.isfile(os.path.join(p, "Preferences")):
                continue
            g = names.get(d, "")
            out.append((d, f"{d} ({g})" if g and g not in d else d))
    except OSError:
        pass
    return out


def _no_update(*a, **k):
    raise RuntimeError("the server PC is updated with ⬆ Update server")


for name, fn in {"_grab_bgra": _grab_bgra, "virtual_screen": virtual_screen,
                 "_ocr_words": _ocr_words, "_ocr_text": _ocr_text,
                 "_uia_text": _uia_text, "_uia_find": _uia_find,
                 "set_clipboard_text": set_clipboard_text,
                 "link_args": link_args, "browser_profiles": browser_profiles, "open_link": open_link,
                 "autostart_on": lambda: False,
                 "autostart_set": lambda on: None,
                 "keep_awake": lambda on: None,
                 "install_update": _no_update,
                 "open_touch_keyboard": lambda: None}.items():
    setattr(K, name, fn)
K._fast_method = lambda: "copy"

# The app window on the server PC's screen: starts small in the taskbar,
# the taskbar's "KeyPresser" button (or the website) brings it up, and
# closing it only hides it (the app keeps running for the website).
SHOW_FILE = "/tmp/kp_show"
_app_init = K.App.__init__


def _app_init_linux(self, root, *a, **k):
    _app_init(self, root, *a, **k)
    self.bg_close = True

    def show():
        try:
            root.deiconify()
            root.state("normal")
            root.lift()
            root.attributes("-topmost", True)
            root.after(300, lambda: root.attributes("-topmost",
                                                    bool(getattr(self, "on_top", False))))
            root.focus_force()
        except Exception:
            pass

    def poll():
        if os.path.exists(SHOW_FILE):
            try:
                os.remove(SHOW_FILE)
            except OSError:
                pass
            show()
        root.after(400, poll)
    root.after(400, poll)
    root.after(1500, lambda: root.iconify())


K.App.__init__ = _app_init_linux
K.update_info = lambda: {"build": 0, "src": "server"}

if __name__ == "__main__":
    os.makedirs(DATA, exist_ok=True)
    url, tok = os.environ.get("KP_URL", ""), os.environ.get("KP_TOKEN", "")
    argv = [sys.argv[0], "--background", "--classic"]
    if url and tok:
        argv += ["--remote-url", url, "--remote-token", tok,
                 "--remote-allow-keys"]
    sys.argv = argv + sys.argv[1:]
    print("☁ server PC app starting:", " ".join(
        a if not a.startswith("kp_") else "kp_…" for a in sys.argv[1:]),
        flush=True)
    import atexit
    import traceback
    atexit.register(lambda: print("☁ app exit", flush=True))
    try:
        K.main()
        print("☁ main() returned (window closed)", flush=True)
    except BaseException:
        traceback.print_exc()
        raise
