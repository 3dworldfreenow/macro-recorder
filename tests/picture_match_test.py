"""🖼 Find picture: the matching itself (no screen needed)."""
import os
import re
import sys

import cv2
import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
src = open(os.path.join(ROOT, "KeyPresser.py"), encoding="utf-8").read()
ns = {"re": re, "base64": __import__("base64")}
for name in ["fnum", "fmt", "match_picture", "_tpl_from_b64"]:
    i = src.index("def " + name + "(")
    j = src.index("\ndef ", i + 5)
    exec(src[i:j], ns)
fail = 0


def check(ok, what):
    global fail
    print(("OK   " if ok else "FAIL ") + what)
    fail |= not ok


rng = np.random.default_rng(1)
scr = (rng.integers(200, 255, (700, 1200, 3))).astype(np.uint8)   # light page


def arrow(img, x, y, col, s=1.0):
    pts = (np.array([[0, 20], [40, 20], [40, 5], [70, 35], [40, 65], [40, 50],
                     [0, 50]]) * s + [x, y]).astype(np.int32)
    cv2.fillPoly(img, [pts], col)
    cv2.putText(img, "Go", (int(x + 6 * s), int(y + 42 * s)),
                cv2.FONT_HERSHEY_SIMPLEX, 0.6 * s, (255, 255, 255), 2)


arrow(scr, 100, 100, (40, 40, 220))           # red arrow  (BGR)
arrow(scr, 600, 400, (40, 40, 220))           # red arrow again
arrow(scr, 900, 150, (220, 80, 40))           # blue arrow (other colour)
arrow(scr, 300, 500, (40, 40, 220), 1.25)     # bigger red arrow
tpl = scr[100:170, 100:172].copy()

m = ns["match_picture"](scr, tpl, 85)
pos = sorted((r["rect"][0], r["rect"][1]) for r in m)
check(pos == [(100, 100), (600, 400)], f"finds both red arrows, once each {pos}")
check(all(r["score"] > 0.95 for r in m), "exact ones score ~100%")
m = ns["match_picture"](scr, tpl, 85, scales=True)
big = [r for r in m if r["rect"][0] in range(290, 311)]
check(len(big) == 1, f"'other zoom' also finds the 125% arrow ({len(m)} found)")
check(not any(abs(r["rect"][0] - 900) < 20 for r in m), "the blue arrow is not a match")
m = ns["match_picture"](scr, scr[600:650, 1000:1060].copy(), 95)
check(len(m) <= 3, f"plain background does not match everywhere ({len(m)})")
ok_, buf = cv2.imencode(".png", tpl)
import base64
t2 = ns["_tpl_from_b64"](base64.b64encode(buf.tobytes()).decode())
check(t2.shape == tpl.shape, "picture saved in the step reads back")
print("PICTURE TEST " + ("FAILED" if fail else "PASSED"))
sys.exit(fail)
