"""Build step: put the GitHub run number into KeyPresser.py and write
version.json (the app checks it to find updates)."""
import json
import os
import re

n = int(os.environ.get("GITHUB_RUN_NUMBER", "0"))
p = "KeyPresser.py"
s = open(p, encoding="utf-8").read()
s, k = re.subn(r"(?m)^APP_BUILD = 0\b", f"APP_BUILD = {n}", s, count=1)
assert k == 1, "APP_BUILD line not found"
open(p, "w", encoding="utf-8").write(s)
msg = (os.environ.get("MSG") or "").split("\n")[0][:200]
json.dump({"build": n, "version": f"2.0.{n}", "notes": msg},
          open("version.json", "w"))
print("build", n, msg)
