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

print("▶ Test buttons")
r = api("/api/cmd", {"cmd": "save_step", "i": -1, "after": -1,
                     "step": {"type": "set", "var": "tb", "op_set": "=", "value": "7"}})
ti = r.get("i")
check(r["ok"], f"a Set step to test is added as step {ti + 1 if ti is not None else '?'}")
api("/api/cmd", {"cmd": "test_step", "i": ti})
ok_ = False
for _ in range(40):
    time.sleep(0.25)
    if "set tb=7" in open(LOG, encoding="utf-8").read():
        ok_ = True
        break
check(ok_, "▶ on a step in the list runs it (set tb=7 in the log)")
time.sleep(1.5)
check(not api("/api/state")["running"], "…and stops after that one step")
r = api("/api/cmd", {"cmd": "test_step_data", "step": {"type": "group", "times": 2, "steps": [
    {"type": "set", "var": "tg", "op_set": "+", "value": "3"}]}})
check(r["ok"], f"▶ Test in the editor ({r.get('msg')})")
ok_ = False
for _ in range(40):
    time.sleep(0.25)
    if "set tg=6" in open(LOG, encoding="utf-8").read():
        ok_ = True
        break
check(ok_, "a group tested from the editor runs its sub-steps (tg=6)")
time.sleep(1.5)
r = api("/api/cmd", {"cmd": "test_step_data", "step": {"type": "set", "var": "ts", "op_set": "=", "value": "1"}})
check(r["ok"], "▶ on a sub-step row runs it")
time.sleep(2.5)
check("set ts=1" in open(LOG, encoding="utf-8").read(), "the sub-step ran (ts=1)")
api("/api/cmd", {"cmd": "delete_step", "i": ti})

print("stage 2: the new step editor")
n0 = len(api("/api/state")["steps"])
good = {"type": "find", "keyword": "Accept | OK", "fmode": "equals", "whole": True,
        "method": "uia", "which": "random", "chance": 33, "button": "Left",
        "on_yes": "Continue", "on_no": "Go to step", "no_step": 1,
        "no_set": {"var": "user", "op": "+", "value": "1"}, "amin": 0.5, "amax": 1}
r = api("/api/cmd", {"cmd": "save_step", "i": -1, "after": 0, "step": good})
check(r["ok"] and r.get("i") == 1, f"new Find step saved as step 2 ({r.get('msg')})")
S = api("/api/state")
check(len(S["steps"]) == n0 + 1 and "33" in S["steps"][1]["desc"],
      f"it shows in the list: {S['steps'][1]['desc'][:70]}")
st = api("/api/step?i=1")["step"]
check(st["no_set"]["var"] == "user" and st["chance"] == 33, "saved fields are kept")
r = api("/api/cmd", {"cmd": "save_step", "i": 1, "step": dict(good, keyword="")})
check(not r["ok"] and "word to find" in r["msg"], f"empty word is refused: {r['msg']}")
r = api("/api/cmd", {"cmd": "save_step", "i": 1,
                     "step": {"type": "key", "key": "ctrl+bogus"}})
check(not r["ok"], f"bad key is refused: {r['msg']}")
grp = {"type": "group", "times": "round(n*2)", "steps": [
    {"type": "key", "key": "j"}, {"type": "wait", "amin": 1, "amax": 1}]}
r = api("/api/cmd", {"cmd": "save_step", "i": 1, "step": grp})
st = api("/api/step?i=1")["step"]
check(r["ok"] and st["times_expr"] == "round(n*2)" and len(st["steps"]) == 2,
      "group with sub-steps + formula saved")
r = api("/api/cmd", {"cmd": "check_step", "step": {"type": "set", "var": "x",
                                                    "op_set": "formula",
                                                    "value": "x*("}})
check(not r["ok"], "bad formula is refused")
api("/api/cmd", {"cmd": "delete_step", "i": 1})
check(len(api("/api/state")["steps"]) == n0, "back to the old steps")

print("   pick a point on screen (job)")
import ctypes
r = api("/api/cmd", {"cmd": "job", "kind": "pick"})
check(r.get("job"), "pick job started")
time.sleep(2.0)
u = ctypes.windll.user32
u.SetCursorPos(333, 222)
time.sleep(0.2)
u.mouse_event(2, 0, 0, 0, 0)
time.sleep(0.05)
u.mouse_event(4, 0, 0, 0, 0)
res = {}
for _ in range(40):
    res = api("/api/job?id=" + r["job"])
    if res.get("done"):
        break
    time.sleep(0.25)
check(res.get("done") and abs(res.get("x", 0) - 333) <= 2 and abs(res.get("y", 0) - 222) <= 2,
      f"picked point came back: {res}")

print("   screenshot of the editor in Edge")
time.sleep(1)
tmpd = os.path.join(ROOT, "edge_shot_profile")
edge = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
p2 = subprocess.Popen([edge, f"--app={url}#edit=0", "--window-size=1000,740",
                       f"--user-data-dir={tmpd}", "--no-first-run"])
time.sleep(7)
shot("kp_new_editor.png")
subprocess.call(["taskkill", "/F", "/PID", str(p2.pid), "/T"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
p3 = subprocess.Popen([edge, f"--app={url}#new=find", "--window-size=1000,740",
                       f"--user-data-dir={tmpd}", "--no-first-run"])
time.sleep(7)
shot("kp_new_editor_find.png")
subprocess.call(["taskkill", "/F", "/PID", str(p3.pid), "/T"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

print("stage 3: variables, projects, script, server, gemini, timers")
r = api("/api/cmd", {"cmd": "set_vars", "g": {"domains": "a.com | b.com"},
                     "p": {"user": "0-9", "last": "9"}})
v = api("/api/vars")
check(r["ok"] and v["p"]["last"] == "9" and v["g"]["domains"] == "a.com | b.com",
      "variables saved (project + global)")
r = api("/api/cmd", {"cmd": "set_vars", "g": {}, "p": {"bad name": "1"}})
check(not r["ok"], "bad variable name refused")
r = api("/api/cmd", {"cmd": "project_new", "name": "Web test"})
pn = r.get("name")
names = [x["name"] for x in api("/api/projects")["projects"]]
check(r["ok"] and pn in names, f"new project made: {pn}")
r = api("/api/cmd", {"cmd": "project_copy", "name": pn})
cp = r.get("name")
r = api("/api/cmd", {"cmd": "project_rename", "name": cp, "new": "Web test 2"})
names = [x["name"] for x in api("/api/projects")["projects"]]
check("Web test 2" in names and cp not in names, "copy + rename")
for nm in (pn, "Web test 2"):
    api("/api/cmd", {"cmd": "project_delete", "name": nm})
names = [x["name"] for x in api("/api/projects")["projects"]]
check(pn not in names and "Web test 2" not in names, "delete")
sc = api("/api/script?what=seq")
check("SEQUENCE" in sc["text"] and '"steps"' in sc["json"], "script view: readable + JSON")
d = json.loads(sc["json"])
d["steps"][0]["name"] = "renamed by script"
r = api("/api/cmd", {"cmd": "script_apply", "what": "seq",
                     "text": json.dumps(d)})
check(r["ok"] and api("/api/state")["steps"][0]["name"] == "renamed by script",
      "script apply changed the step")
r = api("/api/cmd", {"cmd": "script_apply", "what": "seq", "text": "{oops"})
check(not r["ok"], f"broken JSON refused: {r['msg'][:50]}")
api("/api/cmd", {"cmd": "remote_save", "url": "http://127.0.0.1:1",
                 "token": "x", "on": False, "keys": False})
rr = api("/api/remote")
check(rr["url"] == "http://127.0.0.1:1" and not rr["on"], "server settings saved")
j = api("/api/cmd", {"cmd": "job", "kind": "remote_test",
                     "url": "http://127.0.0.1:1", "token": "x"})
for _ in range(60):
    res = api("/api/job?id=" + j["job"])
    if res.get("done"):
        break
    time.sleep(0.25)
check(res.get("done") and not res.get("ok"), f"test connection reports: {res.get('msg')}")
api("/api/cmd", {"cmd": "gemini_save", "key": "test-key-123"})
check(api("/api/meta")["gemini"], "gemini key saved")
api("/api/cmd", {"cmd": "gemini_save", "key": ""})
check(not api("/api/meta")["gemini"], "gemini key removed")
api("/api/cmd", {"cmd": "set_mode", "mode": "timers"})
check(api("/api/state")["mode"] == "timers", "timers tab")
r = api("/api/cmd", {"cmd": "set_timer", "field": "key", "value": "ctrl+j"})
check(r["ok"] and api("/api/state")["timers"]["key"] == "ctrl+j", "timer key = ctrl+j")
r = api("/api/cmd", {"cmd": "set_timer", "field": "key", "value": "ctrl+nope"})
check(not r["ok"], "bad timer key refused")
api("/api/cmd", {"cmd": "point_save", "i": -1,
                 "item": {"x": 10, "y": 20, "min": 5, "max": 9, "click": "Right"}})
api("/api/cmd", {"cmd": "link_save", "i": -1,
                 "item": {"url": "example.com", "mode": "loop", "min": 60, "max": 90}})
T = api("/api/state")["timers"]
check(T["points"][-1]["click"] == "Right" and T["links"][-1]["url"] == "https://example.com",
      "point + link added")
api("/api/cmd", {"cmd": "point_del", "i": len(T["points"]) - 1})
api("/api/cmd", {"cmd": "link_del", "i": len(T["links"]) - 1})
T = api("/api/state")["timers"]
check(all(p["click"] != "Right" for p in T["points"]), "point + link deleted")
time.sleep(1)
shot("kp_new_timers.png")
api("/api/cmd", {"cmd": "set_mode", "mode": "sequence"})

print("closing the window -> KeyPresser should close too")
subprocess.call(["taskkill", "/F", "/IM", "msedge.exe"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
for _ in range(40):
    if kp.poll() is not None:
        break
    time.sleep(0.5)
check(kp.poll() is not None, "KeyPresser closed with its window")
print(f"NEW WINDOW TEST PASSED ({n_ok} checks)")
