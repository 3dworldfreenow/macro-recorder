"""🖼 Find picture, for real: a window with two arrows; KeyPresser must
click the red one (not the blue), use the offset, and say 'not found'
for a picture that isn't there."""
import base64
import ctypes
import io
import json
import os
import subprocess
import sys
import time
import tkinter as tk

from PIL import Image, ImageGrab

try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    pass
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXE = os.path.join(ROOT, "dist", "KeyPresser", "KeyPresser.exe")
LOG = os.path.join(ROOT, "pic_log.txt")
clicks = []

r = tk.Tk()
r.title("PicTest")
r.geometry("900x520+150+120")
r.attributes("-topmost", True)
c = tk.Canvas(r, bg="#f8fafc", highlightthickness=0)
c.pack(fill="both", expand=True)


def arrow(x, y, col, tag):
    c.create_polygon(x, y + 20, x + 40, y + 20, x + 40, y + 5, x + 70, y + 35,
                     x + 40, y + 65, x + 40, y + 50, x, y + 50, fill=col,
                     outline="#111", width=2, tags=tag)
    c.create_text(x + 20, y + 35, text="GO", fill="white",
                  font=("Arial", 11, "bold"), tags=tag)


arrow(80, 80, "#dc2626", "red")
arrow(520, 260, "#2563eb", "blue")
c.create_rectangle(230, 80, 330, 150, fill="#fde68a", outline="", tags="spot")


def hit(e):
    t = c.gettags(c.find_closest(e.x, e.y)[0])
    inside = c.find_overlapping(e.x, e.y, e.x, e.y)
    name = c.gettags(inside[0])[0] if inside else "nothing"
    clicks.append(name)
    print("click", e.x, e.y, name, flush=True)


c.bind("<Button-1>", hit)
state = {}


def b64_of(bbox):
    im = ImageGrab.grab(bbox=bbox, all_screens=True).convert("RGB")
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return base64.b64encode(buf.getvalue()).decode(), im.size


def start():
    r.update()
    x0, y0 = c.winfo_rootx(), c.winfo_rooty()
    red, (w, h) = b64_of((x0 + 76, y0 + 76, x0 + 154, y0 + 148))
    green = Image.new("RGB", (60, 40), "#16a34a")
    buf = io.BytesIO()
    green.save(buf, "PNG")
    absent = base64.b64encode(buf.getvalue()).decode()

    def F(img, extra):
        st = {"type": "find", "look": "picture", "img": img, "img_w": w,
              "img_h": h, "conf": 85, "whole": True, "which": "first",
              "button": "Left", "dx": 0, "dy": 0, "on_yes": "Continue",
              "on_no": "Stop", "amin": 0.8, "amax": 0.8}
        st.update(extra)
        return st
    seq = {"loops": 1, "steps": [
        F(red, {}),
        F(red, {"dx": 190}),                             # → the yellow spot
        F(absent, {"timeout": 1.5, "on_no": "Continue"}),
        F(red, {"button": "None"})]}                     # check only
    json.dump(seq, open(os.path.join(ROOT, "seq_pic.json"), "w"))
    if os.path.exists(LOG):
        os.remove(LOG)
    state["p"] = subprocess.Popen([
        EXE, "--mode", "sequence", "--seq-file",
        os.path.join(ROOT, "seq_pic.json"), "--start", "--no-settings",
        "--delay", "1", "--quit-when-done", "--log", LOG])
    state["t"] = time.time()
    r.after(500, watch)


def watch():
    if state["p"].poll() is None and time.time() - state["t"] < 90:
        r.after(500, watch)
        return
    r.destroy()


r.after(1500, start)
r.mainloop()
log = open(LOG, encoding="utf-8").read() if os.path.exists(LOG) else ""
print("--- log\n" + log)
print("clicks:", clicks)
fails = 0


def check(ok, what):
    global fails
    print(("OK   " if ok else "FAIL ") + what)
    fails += not ok


check(clicks[:2] == ["red", "spot"],
      "clicked the red arrow, then 190 px right of it (offset)")
check("blue" not in clicks, "never clicked the blue arrow")
check(" 3 find notfound" in log, "a picture that isn't there: not found")
check(" 4 find found" in log and len(clicks) == 2,
      "'No click (just check)' finds it without clicking")
check(state["p"].poll() is not None, "the run finished")
print("PICTURE CLICK TEST " + ("PASSED" if not fails else "FAILED"))
sys.exit(1 if fails else 0)
