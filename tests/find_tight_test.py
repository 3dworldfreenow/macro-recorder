"""Find 'Contains': a big box whose text has the phrase must not win."""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
src = open(os.path.join(ROOT, "KeyPresser.py"), encoding="utf-8").read()
ns = {"re": re}
for name in ["_norm", "kw_list", "find_spans", "_ocr_matches", "_inside",
             "_uia_tighten"]:
    i = src.index("def " + name + "(")
    j = src.index("\ndef ", i + 5)
    exec(src[i:j], ns)

KW = "Review Your Options"
body = {"text": "Hi John, your offer is ready. Review Your Options today "
                "and see what fits you best. Thanks, the team",
        "rect": (100, 100, 900, 700), "src": "uia"}
button = {"text": "Review Your Options", "rect": (300, 400, 500, 440),
          "src": "uia"}
fail = 0


def check(ok, what):
    global fail
    print(("OK   " if ok else "FAIL ") + what)
    fail |= not ok


# 1. body + button -> only the button
r = ns["_uia_tighten"]([body, button], "contains", KW, ocr=[])
check(len(r) == 1 and r[0] is button, "big mail box dropped, button kept")
# 2. only the body -> OCR spot inside it is used
spot = [{"text": KW, "rect": (320, 300, 520, 320), "src": "ocr"}]
r = ns["_uia_tighten"]([body], "contains", KW, ocr=spot)
check(r == spot, "big box only: clicks the phrase's own spot (OCR)")
# 3. only the body, OCR finds nothing -> nothing (no click in the middle)
r = ns["_uia_tighten"]([body], "contains", KW, ocr=[])
check(r == [], "big box only, phrase not seen: no wrong click")
# 4. equals is unchanged
r = ns["_uia_tighten"]([body, button], "equals", KW, ocr=[])
check(len(r) == 2, "Equals unchanged")
# 5. the phrase is matched as one piece, not word by word
lines = [("please Review Your Options today",
          [(w, (i * 60, 0, i * 60 + 50, 20)) for i, w in
           enumerate("please Review Your Options today".split())]),
         ("Your account options are ready",
          [(w, (i * 60, 40, i * 60 + 50, 60)) for i, w in
           enumerate("Your account options are ready".split())])]
m = ns["_ocr_matches"](lines, "contains", KW)
check(len(m) == 1 and m[0]["rect"] == (60, 0, 230, 20),
      "OCR: whole phrase only, box covers the 3 words")
print("FIND TEST " + ("FAILED" if fail else "PASSED"))
sys.exit(fail)
