"""📋 Saved lists in Gmail links: {domains} -> the whole list at run time."""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
src = open(os.path.join(ROOT, "KeyPresser.py"), encoding="utf-8").read()
ns = {"re": re}
i = src.index("GMAIL_FOLDERS = ")
exec(src[i:src.index("\ndef ", i)], ns)
for name in ["gmail_query", "gmail_url", "gmail_lists", "parse_gmail_url"]:
    if "def " + name + "(" not in src:
        continue
    k = src.index("def " + name + "(")
    exec(src[k:src.index("\ndef ", k + 5)], ns)
fail = 0


def check(ok, what):
    global fail
    print(("OK   " if ok else "FAIL ") + what)
    fail |= not ok


V = {"domains": "gmail.com, yahoo.com\nmy site.in", "one": "x.com"}
u = ns["gmail_url"](ns["gmail_query"](["{domains}"], folder="Spam", sender=True))
check("{domains}" in u, f"the link keeps {{domains}}: {u}")
r = ns["gmail_lists"](u, V)
check(r.endswith("from%3A%7Bgmail.com+yahoo.com+%22my+site.in%22%7D"),
      f"run time: from:{{gmail.com yahoo.com \"my site.in\"}} -> {r}")
u2 = ns["gmail_url"](ns["gmail_query"](["{domains}", "bob.com"], folder="Inbox"))
r2 = ns["gmail_lists"](u2, V)
check("%7B%7B" not in r2 and "gmail.com+yahoo.com" in r2,
      f"inside an OR group: no double braces -> {r2}")
check(ns["gmail_lists"](ns["gmail_url"]("{one}"), V).endswith("#search/x.com"),
      "a one-word list is just the word")
check(ns["gmail_lists"](u, {}) == u, "an unknown name is left as it is")
if "parse_gmail_url" in ns:
    p = ns["parse_gmail_url"](u)
    check(p["words"] == ["{domains}"] and p["sender"],
          f"reading the link back keeps {{domains}} ({p['words']})")
print("GMAIL LISTS TEST " + ("FAILED" if fail else "PASSED"))
sys.exit(fail)
