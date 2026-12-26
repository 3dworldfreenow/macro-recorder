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
# the server: a fingerprint of its code, so it only offers an update when
# server.py really changed
import hashlib
sp = os.path.join("server", "server.py")
st = open(sp, encoding="utf-8").read()
code = hashlib.md5(st.encode("utf-8")).hexdigest()[:12]
st, k1 = re.subn(r'(?m)^SERVER_CODE = ""', f'SERVER_CODE = "{code}"', st, count=1)
st, k2 = re.subn(r"(?m)^SERVER_BUILD = 0\b", f"SERVER_BUILD = {n}", st, count=1)
assert k1 == 1 and k2 == 1, "SERVER_CODE / SERVER_BUILD not found"
open(sp, "w", encoding="utf-8", newline="\n").write(st)
msg = (os.environ.get("MSG") or "").split("\n")[0][:200]
json.dump({"build": n, "version": f"2.0.{n}", "notes": msg,
           "server_code": code},
          open("version.json", "w"))
print("build", n, msg)
