"""End-to-end test: Flask server <-> KeyPresser (run on the Windows test PC)."""
import http.cookiejar
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
EXE = os.path.join(ROOT, "dist", "KeyPresser", "KeyPresser.exe")
PORT = 5055
B = f"http://127.0.0.1:{PORT}"
LOG = os.path.join(ROOT, "remote_log.txt")
ok_count = 0


def check(cond, what):
    global ok_count
    if not cond:
        print("FAIL:", what)
        sys.exit(1)
    ok_count += 1
    print("  ✔", what)


data = tempfile.mkdtemp()
env = dict(os.environ, KP_DATA=data, KP_ADMIN_PASSWORD="pw123")
tok = subprocess.check_output([sys.executable, os.path.join(ROOT, "server",
                                                             "server.py"),
                               "--add-pc", "PC-1"], env=env, text=True).strip()
srv = subprocess.Popen([sys.executable, os.path.join(ROOT, "server",
                                                     "server.py"),
                        "--port", str(PORT)], env=env)
time.sleep(3)

cj = http.cookiejar.CookieJar()
op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
op.open(B + "/login", data=b"password=pw123")


def ui(method, path, body=None):
    r = urllib.request.Request(B + path, method=method,
                               data=json.dumps(body).encode()
                               if body is not None else None,
                               headers={"Content-Type": "application/json"})
    return json.loads(op.open(r, timeout=30).read())


def state():
    return ui("GET", "/ui/pc/PC-1/state?live=1")


def cmd(c, **kw):
    t = time.time()
    cid = ui("POST", "/ui/pc/PC-1/cmd", dict(cmd=c, **kw))["id"]
    for _ in range(400):
        a = ui("GET", f"/ui/pc/PC-1/ack/{cid}")
        if a.get("id"):
            return a, time.time() - t
        time.sleep(0.05)
    return {}, time.time() - t


def wait_for(fn, secs, what):
    end = time.time() + secs
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(0.25)
    check(False, what)


def log_lines(pattern):
    try:
        with open(LOG, encoding="utf-8") as f:
            return [ln for ln in f if pattern in ln]
    except OSError:
        return []


# a sequence: set n++, then a long wait (to test skip / set var)
seq = {"loops": 0, "steps": [
    {"type": "set", "var": "n", "op_set": "+", "value": "1",
     "amin": 0, "amax": 0},
    {"type": "wait", "name": "long wait", "amin": 30, "amax": 30}]}
seqf = os.path.join(ROOT, "seq_remote.json")
with open(seqf, "w") as f:
    json.dump(seq, f)
if os.path.exists(LOG):
    os.remove(LOG)
args = ["--mode", "sequence", "--seq-file", seqf, "--no-settings",
        "--log", LOG, "--remote-url", B, "--remote-token", tok,
        "--remote-allow-keys"]
kp = subprocess.Popen([EXE] + args)

print("1) PC connects")
s = wait_for(lambda: (lambda x: x if x["online"] else None)(state()), 30,
             "PC-1 comes online")
check(s["state"] == "stopped", "status: stopped")
check(str(s["version"]).startswith("2.0"), f"version sent ({s['version']})")
check(s.get("auth") == "signed",
      f"🔐 the app signs its requests (no token sent) ({s.get('auth')})")
started1 = None

print("2) live mode + start")
ui("POST", "/ui/pc/PC-1/live", {"on": True})
time.sleep(3)
check(state()["live"], "live is on")
a, dt = cmd("start")
print(f"     start ack in {dt:.2f}s: {a}")
check(a.get("ok") and dt < 3, "start command arrives fast in live")
wait_for(lambda: state()["state"] == "running", 10, "state running")
wait_for(lambda: log_lines("set n=1"), 10, "step 1 ran (n=1)")

print("3) skip step / set var")
time.sleep(1.5)
a, dt = cmd("set_var", name="n", value="100")
check(a.get("ok"), f"set var ack ({a.get('msg')})")
a, dt = cmd("skip_step")
check(a.get("ok"), "skip ack")
wait_for(lambda: log_lines("set n=101"), 6,
         "long wait skipped, next loop used n=100 -> 101")
a, dt = cmd("goto_step", n=1)
check(a.get("ok"), "goto ack")
wait_for(lambda: log_lines("set n=102"), 6, "go to step 1 -> n=102")

print("4) pause / resume")
a, _ = cmd("pause")
wait_for(lambda: state()["state"] == "paused", 6, "state paused")
a, _ = cmd("resume")
wait_for(lambda: state()["state"] == "running", 6, "state running again")
a, _ = cmd("stop")
wait_for(lambda: state()["state"] == "stopped", 10, "stopped")

print("5) live screen")
cmd("shot", every=1)
wait_for(lambda: state()["shot_time"] > 0, 15, "a screenshot arrived")
img = op.open(B + "/ui/pc/PC-1/shot.jpg").read()
open(os.path.join(ROOT, "kp_remote_screen.jpg"), "wb").write(img)
check(img[:2] == b"\xff\xd8" and len(img) > 2000,
      f"it is a JPEG ({len(img) // 1024} KB)")
t1 = state()["shot_time"]
time.sleep(3.5)
check(state()["shot_time"] > t1, "screen keeps refreshing in live")
cmd("shot", every=0.25)
last, got, sizes = state()["shot_time"], 0, []
t0 = time.time()
while time.time() - t0 < 5:
    r_ = op.open(B + f"/ui/pc/PC-1/shot.jpg?after={last}", timeout=10)
    t_ = float(r_.headers.get("X-Shot-Time") or 0)
    data_ = r_.read()
    if t_ > last:
        last, got = t_, got + 1
        sizes.append(len(data_))
print(f"     fast mode: {got / 5:.1f} pictures/s, about {sum(sizes) // max(1, len(sizes)) // 1024} KB each")
check(got / 5 >= 2.5, "⚡ fast live screen: at least 2.5 pictures per second")
tick = subprocess.Popen(["powershell", "-NoProfile", "-File",
                         os.path.join(HERE, "ticker.ps1")])
time.sleep(4)
cmd("shot", every=1 / 30)
time.sleep(2)
strm = op.open(B + "/ui/pc/PC-1/stream.mjpg", timeout=15)
n_, t0, buf = 0, time.time(), b""
while time.time() - t0 < 5:
    buf += strm.read1(65536)
    n_ += buf.count(b"--frame")
    buf = buf[-10:]
strm.close()
st_ = state()
print(f"     🎬 stream mode: {n_ / 5:.1f} pictures/s in the dashboard stream "
      f"(server got {st_.get('fps')}/s) - times: {st_.get('stream')}")
check(n_ / 5 >= 1, "🎬 stream mode works (speed depends on the PC; "
      "this test VM has no graphics card)")
cmd("shot", every=0.1, smart=True)
time.sleep(2)
kinds, nb, after, t0 = [], 0, 0, time.time()
while time.time() - t0 < 6:
    raw = op.open(B + f"/ui/pc/PC-1/smart?after={after}", timeout=10).read()
    hl = int.from_bytes(raw[:4], "big")
    for f in json.loads(raw[4:4 + hl])["frames"]:
        kinds.append(f["kind"])
        nb += f["len"]
        after = f["sid"]
print(f"     🧩 smart: {len(kinds)} updates in 6 s ({kinds.count('key')} full, "
      f"{kinds.count('delta')} only-changes), {nb / 6 / 1024:.1f} KB/s - "
      f"{state().get('stream')}")
check("key" in kinds and kinds.count("delta") >= 3,
      "🧩 smart live: one full picture, then only the changed squares")
a, _ = cmd("shot", hd=True)
hd = op.open(B + "/ui/pc/PC-1/hd.jpg", timeout=20).read()
from PIL import Image as _I
import io as _io
_w, _h = _I.open(_io.BytesIO(hd)).size
print(f"     📸 HD: {a.get('msg')} · {_w}x{_h}")
check(a.get("ok") and _w >= 1000, f"📸 HD picture is full size ({_w}x{_h})")
a, _ = cmd("steppics", mode="every")
check(a.get("ok"), f"📷 step pictures on ({a.get('msg')})")
cmd("start")
time.sleep(8)
cmd("stop")
time.sleep(1)
pics = json.loads(op.open(B + "/ui/pc/PC-1/steppics", timeout=10).read())["pics"]
print("     📷", [p_["label"][:50] for p_ in pics[:4]])
check(len(pics) >= 2, f"📷 a picture after each step arrived ({len(pics)})")
cmd("steppics", mode="off")
tick.kill()
cmd("shot", every=1)

print("5b) see / edit files from the server")
txt = '{\n "keypresser_project": 1,\n "seqs": [],\n "pvars": {"from": "server"}\n}'
a, _ = cmd("put_file", path="projects/Edited online.json", text=txt)
check(a.get("ok"), f"save a project file from the server ({a.get('msg')})")
a, _ = cmd("get_file", path="projects/Edited online.json")
f_ = ui("GET", "/ui/pc/PC-1/file?path=" +
        urllib.parse.quote("projects/Edited online.json"))
check(a.get("ok") and f_.get("text") == txt,
      f"read the file back on the server ({a.get('msg')})")
a, _ = cmd("put_file", path="projects/Edited online.json", text="{bad json")
check(not a.get("ok") and "JSON" in a.get("msg", ""),
      f"bad JSON is refused ({a.get('msg')})")
a, _ = cmd("put_file", path="projects/Not a project.json", text='{"a": 1}')
check(not a.get("ok") and "project" in a.get("msg", ""),
      f"a file that is not a project is refused ({a.get('msg')})")
a, _ = cmd("get_file", path="../../Windows/win.ini")
check(not a.get("ok"), f"other files can't be read ({a.get('msg')})")

print("5c) ▶ run one step / a group from the server")
if state()["state"] != "stopped":
    cmd("stop")
    wait_for(lambda: state()["state"] == "stopped", 20, "stopped before run_step")


def run_done():
    time.sleep(2.5)                     # the run ends; the state catches up
    wait_for(lambda: state()["state"] == "stopped", 15, "stopped after the run")


a, _ = cmd("run_step", delay=0, step={"type": "set", "var": "n",
                                      "op_set": "=", "value": "42"})
check(a.get("ok"), f"run a step sent from the server ({a.get('msg')})")
wait_for(lambda: log_lines("set n=42"), 15, "the step ran (n=42)")
run_done()
rr = wait_for(lambda: (lambda r: r if r.get("title") else None)(
    ui("GET", f"/ui/pc/PC-1/runresult?id={a.get('id')}")), 20,
    "📋 run report came back")
if rr:
    ch = {v["name"]: v["new"] for v in rr.get("changed", [])}
    check(ch.get("n") == "42", f"report: n changed to 42 ({ch})")
    check(rr.get("ok") is True, f"report: ok ({rr.get('end')})")
    check(len(rr.get("did", [])) >= 1, f"report: what it did ({rr.get('did')})")
    check(len(rr.get("pic", "")) > 5000, "report: screen picture after")
a, _ = cmd("run_step", delay=0, step={
    "type": "ai", "ai_src": "text", "ai_text": "Please pay the invoice today",
    "save_as": "reply", "min_words": 3, "ready_mode": "only",
    "ready": [{"words": "bill | invoice", "replies": ["Thanks, I will pay it today."]}],
    "on_yes": "Continue", "on_no": "Stop"})
check(a.get("ok"), f"run an AI (ready reply) step ({a.get('msg')})")
ai = wait_for(lambda: (state().get("ai") or {}).get("text"), 20,
              "🤖 the AI reply shows on the server page")
check(ai == "Thanks, I will pay it today.", f"…the full reply: {ai!r}")
run_done()
a, _ = cmd("run_step", delay=0, step={"type": "group", "steps": [
    {"type": "ai", "ai_src": "text", "ai_text": "Hello there", "save_as": "reply",
     "min_words": 3, "ready_mode": "only",
     "ready": [{"words": "invoice", "replies": ["Paid."]}],
     "on_yes": "Continue", "on_no": "Continue"},
    {"type": "paste", "source": "fixed", "text": "{reply}", "how": "paste"}]})
check(a.get("ok"), f"AI with no reply, then Paste {{reply}} ({a.get('msg')})")
wait_for(lambda: log_lines("paste empty reply"), 20,
         "Paste does not type “{reply}” when the AI made no reply")
check(not log_lines("paste '{reply}'"), "…nothing was pasted")
run_done()
rr = ui("GET", f"/ui/pc/PC-1/runresult?id={a.get('id')}")
check("has no text yet" in str(rr.get("end", "")),
      f"…and it says why: {rr.get('end')}")
a, _ = cmd("run_step", delay=0, step={"type": "group", "times": 2, "steps": [
    {"type": "set", "var": "g", "op_set": "+", "value": "5"}]})
check(a.get("ok"), f"run a group ({a.get('msg')})")
wait_for(lambda: log_lines("set g=10"), 15, "the group ran 2 times (g=10)")
run_done()
before = len(log_lines("set n="))
a, _ = cmd("run_step", delay=0, path=[1], one_based=True)
check(a.get("ok"), f"run step number 1 of the sequence ({a.get('msg')})")
wait_for(lambda: len(log_lines("set n=")) > before, 15, "step 1 ran")
run_done()
a, _ = cmd("run_step", path=[9], one_based=True)
check(not a.get("ok") and "no such" in a.get("msg", ""),
      f"step 9 does not exist ({a.get('msg')})")
def main_shown():
    import ctypes
    u = ctypes.windll.user32
    h = u.FindWindowW(None, "KeyPresser")
    return bool(h and u.IsWindowVisible(h))


before_vis = main_shown()
a, _ = cmd("run_step", delay=0, step={"type": "wait", "amin": 8, "amax": 8})
check(a.get("ok"), f"a long step runs ({a.get('msg')})")
time.sleep(1.5)
check(not main_shown(), "🤫 run from the server: the app window stays hidden "
      "(only the small step panel)")
a2, _ = cmd("run_step", step={"type": "wait", "amin": 1, "amax": 1})
check(not a2.get("ok"), f"no second run while one runs ({a2.get('msg')})")
cmd("stop")
time.sleep(2.5)
wait_for(lambda: state()["state"] == "stopped", 20, "stopped")
time.sleep(1)
check(main_shown() == before_vis,
      f"after the run the window is as it was before (shown: {before_vis})")
print("5d) ⏰ start later from the server, keep awake, cancel")
a, _ = cmd("start_later", minutes=30, awake=True)
check(a.get("ok"), f"timer set ({a.get('msg')})")
sc = wait_for(lambda: state().get("sched"), 20, "the server sees the timer")
check(bool(sc) and 1700 < sc.get("left", 0) <= 1800, f"…about 30 min left ({sc})")
pw = subprocess.run(["powercfg", "/requests"], capture_output=True, text=True).stdout
print(pw)
check("keypresser" in pw.lower(), "☕ Windows shows KeyPresser keeping the PC awake")
a, _ = cmd("cancel_later")
check(a.get("ok"), f"cancel from the server ({a.get('msg')})")
wait_for(lambda: state().get("sched") is None, 20, "timer gone")
a, _ = cmd("start_later", minutes=0.15, awake=False)       # 9 seconds
check(a.get("ok"), f"short timer ({a.get('msg')})")
wait_for(lambda: state()["state"] == "running", 40, "⏰ it started on its own")
check(not main_shown(), "…quietly (timer set from the server)")
cmd("stop")
time.sleep(2.5)
wait_for(lambda: state()["state"] == "stopped", 20, "stopped")

print("5e) 🚀 fast live screen (WebRTC) from the real exe")


def fast_screen_check():
    import asyncio
    from aiortc import RTCPeerConnection, RTCSessionDescription

    async def go():
        pc = RTCPeerConnection()
        pc.addTransceiver("video", direction="recvonly")
        got = {}

        @pc.on("track")
        def on_track(tr):
            got["track"] = tr
        await pc.setLocalDescription(await pc.createOffer())
        r = ui("POST", "/ui/cam/PC-1/start", {"src": "screen", "q": "mid"})
        sid = r["sid"]
        ui("POST", f"/ui/cam/{sid}/send", {"type": "offer",
                                           "sdp": pc.localDescription.sdp})
        after, end = 0, time.time() + 40
        while time.time() < end and not pc.remoteDescription:
            m = await asyncio.get_running_loop().run_in_executor(
                None, lambda: ui("GET", f"/ui/cam/{sid}/recv?after={after}"
                                 "&wait=10"))
            after = m.get("n", after)
            for x in m.get("msgs", []):
                if x.get("type") == "answer":
                    await pc.setRemoteDescription(
                        RTCSessionDescription(x["sdp"], "answer"))
                elif x.get("type") == "state" and x.get("err"):
                    raise RuntimeError(x["err"])
        if not pc.remoteDescription:
            raise RuntimeError("no answer from the PC")
        t0 = time.time()
        while "track" not in got and time.time() - t0 < 20:
            await asyncio.sleep(0.2)
        n, t0, size = 0, time.time(), None
        while n < 20 and time.time() - t0 < 30:
            f = await asyncio.wait_for(got["track"].recv(), 15)
            size = (f.width, f.height)
            n += 1
        secs = time.time() - t0
        ui("POST", f"/ui/cam/{sid}/stop", {})
        await pc.close()
        return n, secs, size
    return asyncio.run(go())


try:
    n, secs, size = fast_screen_check()
except Exception as e:
    n, secs, size = 0, 0, str(e)
check(n >= 20, f"🚀 live video frames from the exe: {n} in {secs:.1f} s, "
      f"{size}")
check(n / max(secs, 0.1) >= 5, f"…at {n / max(secs, 0.1):.0f} frames/s")

# back to how the next checks expect it: the sequence running (window hidden)
cmd("start")
wait_for(lambda: state()["state"] == "running", 20, "running again")
time.sleep(2)

print("6) remote keyboard + click into the test window")
subprocess.call(["powershell", "-NoProfile", "-Command",
                 "(New-Object -ComObject WScript.Shell).AppActivate('TextTest')"])
time.sleep(1)
pos = open(os.path.join(ROOT, "texttest_pos.txt")).read().split()
bx, by = int(pos[4]), int(pos[5])
vw, vh = 1024, 768
a, dt = cmd("click", fx=bx / vw, fy=by / vh)
check(a.get("ok"), f"remote click ({a.get('msg')})")
time.sleep(0.5)
a, dt = cmd("type", text="hello remote")
check(a.get("ok"), "remote type")
a, dt = cmd("key", key="shift+1")
check(a.get("ok"), f"remote key shift+1 in {dt:.2f}s")
time.sleep(1)
try:
    box = open(os.path.join(ROOT, "texttest_box.txt"),
               encoding="utf-8-sig").read()
except OSError:
    box = ""
print("     text box:", repr(box))
check(box == "hello remote!", "text box shows: hello remote!")

print("7) dashboard page in Chrome")
try:
    from selenium import webdriver
    from selenium.webdriver.common.by import By
    o = webdriver.ChromeOptions()
    o.add_argument("--window-size=1280,900")
    o.add_argument("--headless=new")
    d = webdriver.Chrome(options=o)
    d.get(B + "/login")
    d.find_element(By.NAME, "password").send_keys("pw123\n")
    time.sleep(2)
    d.get(B + "/")
    time.sleep(3)
    d.save_screenshot(os.path.join(ROOT, "kp_server_home.png"))
    d.get(B + "/pc/PC-1")
    time.sleep(5)
    d.save_screenshot(os.path.join(ROOT, "kp_server_pc.png"))
    d.quit()
    check(True, "dashboard screenshots saved")
except Exception as e:
    print("  (dashboard screenshot skipped:", e, ")")

print("8) restart app from the server")
started1 = state()["started"]
a, _ = cmd("restart_app")
check(a.get("ok"), "restart ack")
time.sleep(8)
check(kp.poll() is not None, "old KeyPresser closed itself")
wait_for(lambda: (state()["started"] or 0) > (started1 or 0), 40,
         "a new KeyPresser started and connected")
a, dt = cmd("stop")
if not a.get("ok"):
    a, dt = cmd("stop")
if not a.get("ok"):
    st_ = state()
    print("   state:", {k: st_.get(k) for k in ("online", "state", "live",
                                                 "age", "status")})
    print("   server log:", st_.get("log", [])[-8:])
    try:
        print("   app log:", open(LOG, encoding="utf-8").read()[-1500:])
    except OSError:
        pass
check(a.get("ok"), f"new KeyPresser answers commands ({dt:.1f}s)")
subprocess.call(["taskkill", "/F", "/IM", "KeyPresser.exe"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
srv.terminate()
print(f"REMOTE TEST PASSED ({ok_count} checks)")
