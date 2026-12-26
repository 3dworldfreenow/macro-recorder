"""Test the new window on the Windows test PC (KeyPresser + Edge app window)."""
import json
import os
import re
import subprocess
import sys
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXE = os.path.join(ROOT, "dist", "KeyPresser", "KeyPresser.exe")
LOG = os.path.join(ROOT, "webui_log.txt")
n_ok = 0


def check(c, what):
    global n_ok
    if not c:
        print("FAIL:", what)
        sys.exit(1)
    n_ok += 1
    print("  ok:", what)


def shot(name):
    subprocess.call(["powershell", "-NoProfile", "-Command",
                     "Add-Type -AssemblyName System.Drawing; $b=New-Object "
                     "System.Drawing.Bitmap 1024,768; [System.Drawing.Graphics]"
                     "::FromImage($b).CopyFromScreen(0,0,0,0,[System.Drawing."
                     f"Size]::new(1024,768)); $b.Save('{os.path.join(ROOT, name)}')"])


seq = {"seqs": [
    {"name": "Main", "loops": "0", "steps": [
        {"type": "set", "name": "count", "var": "n", "op_set": "+",
         "value": "1", "amin": 0.5, "amax": 0.5},
        {"type": "wait", "name": "short wait", "amin": 1.5, "amax": 1.5},
        {"type": "wait", "name": "B", "amin": 0.2, "amax": 0.2},
        {"type": "wait", "name": "C", "amin": 0.2, "amax": 0.2}]},
    {"name": "Second", "loops": "1", "steps": [
        {"type": "wait", "amin": 1, "amax": 1}]}]}
f = os.path.join(ROOT, "seq_webui.json")
json.dump(seq, open(f, "w"))
if os.path.exists(LOG):
    os.remove(LOG)
kp = subprocess.Popen([EXE, "--webui", "--no-settings", "--mode", "sequence",
                       "--seq-file", f, "--log", LOG, "--delay", "1"])
url = None
for _ in range(60):
    time.sleep(0.5)
    try:
        m = re.search(r"webui (http://\S+)", open(LOG, encoding="utf-8").read())
    except OSError:
        m = None
    if m:
        url = m.group(1)
        break
check(url, f"KeyPresser started its window server ({url})")
base, tok = url.split("/?t=")


def api(path, body=None):
    r = urllib.request.Request(base + path, method="POST" if body is not None
                               else "GET", data=json.dumps(body).encode()
                               if body is not None else None,
                               headers={"X-KP": tok,
                                        "Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(r, timeout=10).read())


try:
    urllib.request.urlopen(base + "/api/state", timeout=5)
    check(False, "state without key should be refused")
except urllib.error.HTTPError as e:
    check(e.code == 403, "no key -> refused (403)")

time.sleep(6)                      # Edge window opens
S = api("/api/state")
check(len(S["steps"]) == 4 and S["seqs"][1]["name"] == "Second",
      "state: 4 steps, 2 sequences")
check(not S["running"], "not running")
shot("kp_new_ui.png")

api("/api/cmd", {"cmd": "move_step", "from": 3, "to": 1})
S = api("/api/state")
check([s["name"] for s in S["steps"]] == ["count", "C", "short wait", "B"],
      "drag & drop move: C is now step 2")
api("/api/cmd", {"cmd": "delete_step", "i": 3})
check(len(api("/api/state")["steps"]) == 3, "delete step")
api("/api/cmd", {"cmd": "set_loops", "value": "2"})
check(api("/api/state")["loops"] == "2", "repeat = 2")
api("/api/cmd", {"cmd": "set_then", "then": "next"})
check(api("/api/state")["then"] == "next", "when finished = next sequence")
api("/api/cmd", {"cmd": "select_seq", "i": 1})
check(api("/api/state")["cur"] == 1, "switch to sequence 2")
api("/api/cmd", {"cmd": "select_seq", "i": 0})

api("/api/cmd", {"cmd": "start"})
seen = set()
ns, curs = set(), set()
t0 = time.time()
while time.time() - t0 < 12:
    S = api("/api/state")
    if S["running"]:
        seen.add(S["now"])
        ns.add(S["vars"].get("n"))
        curs.add(S["cur"])
        if S["now"] == 2 and not os.path.exists(os.path.join(ROOT, "kp_new_ui_running.png")):
            shot("kp_new_ui_running.png")
    time.sleep(0.2)
check({0, 1, 2} <= seen, f"running: the current step moves 0→1→2 ({sorted(seen)})")
check({"1", "2"} <= ns, f"variables shown live (n = {sorted(x for x in ns if x)})")
check(1 in curs, "after 2 loops it went to the next sequence")
api("/api/cmd", {"cmd": "stop"})
time.sleep(2)
check(not api("/api/state")["running"], "stop")

print("closing the window -> KeyPresser should close too")
subprocess.call(["taskkill", "/F", "/IM", "msedge.exe"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
for _ in range(40):
    if kp.poll() is not None:
        break
    time.sleep(0.5)
check(kp.poll() is not None, "KeyPresser closed with its window")
print(f"NEW WINDOW TEST PASSED ({n_ok} checks)")
