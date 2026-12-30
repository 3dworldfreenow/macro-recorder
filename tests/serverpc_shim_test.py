"""☁ Server PC: check the Linux adapter on a virtual screen.
Opens a page in real Chrome through the app's own open_link, then finds
its words with the app's own find code (Tesseract instead of Windows OCR).
Run: DISPLAY=:99 python3 tests/serverpc_shim_test.py"""
import os
import sys
import tempfile
import time
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server", "serverpc"))
sys.path.insert(0, ROOT)

try:
    import tkinter  # noqa: F401
    import pynput   # noqa: F401
except ImportError:                      # bare test box: stand-ins only
    class _Any(types.ModuleType):
        def __getattr__(self, n):
            if n.startswith("__"):
                raise AttributeError(n)
            class _M(type):
                def __getattr__(c, a):
                    return a
            return _M(n, (), {"__init__": lambda s, *a, **k: None,
                              "__getattr__": lambda s, a: None})
    for m in ("tkinter", "tkinter.ttk", "tkinter.font", "tkinter.messagebox",
              "tkinter.simpledialog", "tkinter.filedialog", "pynput",
              "pynput.keyboard", "pynput.mouse"):
        sys.modules[m] = _Any(m)
    sys.modules["tkinter"].ttk = sys.modules["tkinter.ttk"]

os.environ.setdefault("DISPLAY", ":99")
os.environ["KP_CHROME_DATA"] = tempfile.mkdtemp(prefix="kpchrome")
if not os.path.exists(os.environ.get("KP_CHROME", "/usr/bin/google-chrome")):
    import shutil
    os.environ["KP_CHROME"] = shutil.which("google-chrome") or \
        shutil.which("chromium")
import kp_linux  # noqa: E402,F401
import KeyPresser as K  # noqa: E402

page = os.path.join(tempfile.mkdtemp(), "t.html")
with open(page, "w") as f:
    f.write("<body style='font:28px sans-serif;margin:80px'>"
            "<p>Hello server world</p><button style='font-size:28px'>"
            "Review Your Options</button><p>Leave site?</p></body>")
args = K.link_args("file://" + page, {"profile_dir": "Gmail 1"})
print("chrome:", " ".join(args[:3]), "...")
assert "--user-data-dir=" + os.environ["KP_CHROME_DATA"] in args
assert "--profile-directory=Gmail 1" in args
K.open_link("file://" + page, {"profile_dir": "Gmail 1"})
vx, vy, vw, vh = K.virtual_screen()
print("screen", vw, vh)
ok = False
for _ in range(40):
    time.sleep(0.5)
    lines = K._ocr_words(vx, vy, vw, vh)
    txt = " | ".join(t for t, _ in lines)
    if "Review Your Options" in txt:
        ok = True
        break
print("ocr:", txt[:300])
assert ok, "page text not read"
ln = next(ws for t, ws in lines if "Review Your Options" in t)
l, t, r, b = ln[0][1]
assert 0 <= l < vw and 0 <= t < vh and r > l and b > t, ln
jpg, size = K.screen_jpeg(800)
assert jpg[:2] == b"\xff\xd8" and size == f"{vw}x{vh}", size
os.system("pkill -f kpchrome >/dev/null 2>&1")
time.sleep(2)
print("profiles:", K.browser_profiles("Chrome"))
assert ("Gmail 1", "Gmail 1") in K.browser_profiles("Chrome")
os.system("pkill -f kpchrome >/dev/null 2>&1")
print("SERVER PC SHIM OK")
