"""Stage 2 test: the phone (emulator) connects to a real KeyPresser server
running on the CI machine, and the server controls it."""
import base64
import http.cookiejar
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
OUT = os.path.join(ROOT, "android-shots")
os.makedirs(OUT, exist_ok=True)
PORT = 5077
B = f"http://127.0.0.1:{PORT}"
PKG = "com.keypresser.touch"
fails = 0


def check(c, what):
    global fails
    print(("OK   " if c else "FAIL ") + what, flush=True)
    if not c:
        fails += 1
    return c


def adb(*a):
    return subprocess.run(["adb", "shell"] + list(a), capture_output=True, text=True).stdout


data = tempfile.mkdtemp()
env = dict(os.environ, KP_DATA=data, KP_ADMIN_PASSWORD="pw123")
srvpy = os.path.join(ROOT, "server", "server.py")
tok = subprocess.check_output([sys.executable, srvpy, "--add-pc", "Phone"], env=env, text=True).strip()
srv = subprocess.Popen([sys.executable, srvpy, "--port", str(PORT)], env=env)
time.sleep(3)
op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
op.open(B + "/login", data=b"password=pw123")


def ui(method, path, body=None, raw=False):
    r = urllib.request.Request(B + path, method=method,
                               data=json.dumps(body).encode() if body is not None else None,
                               headers={"Content-Type": "application/json"})
    d = op.open(r, timeout=30).read()
    return d if raw else json.loads(d or b"{}")


def state():
    return ui("GET", "/ui/pc/Phone/state?live=1")


def cmd(c, **kw):
    cid = ui("POST", "/ui/pc/Phone/cmd", dict(cmd=c, **kw))["id"]
    for _ in range(300):
        a = ui("GET", f"/ui/pc/Phone/ack/{cid}")
        if a.get("id"):
            return a
        time.sleep(0.1)
    return {}


def wait_for(fn, secs):
    end = time.time() + secs
    while time.time() < end:
        try:
            v = fn()
            if v:
                return v
        except Exception:
            pass
        time.sleep(0.5)
    return None


def b64(o):
    return base64.b64encode(json.dumps(o).encode()).decode()


try:
    seq = {"name": "Server test", "loops": 1, "vars": {"n": "0"}, "steps": [
        {"type": "set", "var": "n", "op_set": "+", "value": "1"},
        {"type": "wait", "name": "long wait", "amin": 20, "amax": 20}]}
    remote = {"url": f"http://10.0.2.2:{PORT}", "token": tok, "on": True, "keys": True}
    adb("am", "start", "-n", f"{PKG}/.MainActivity", "--es", "kp_remote_b64", b64(remote),
        "--es", "kp_import_b64", b64(seq))

    print("1) the phone connects")
    s = wait_for(lambda: (lambda x: x if x["online"] else None)(state()), 40)
    check(bool(s), "phone comes online on the server")
    s = s or state()
    check(s.get("android") is True, "server knows it is a phone")
    check(str(s.get("version", "")).startswith("android"), f"version sent ({s.get('version')})")
    check(s.get("auth") == "signed", f"🔐 requests are signed ({s.get('auth')})")
    check(s.get("project") == "Test", f"project shown ({s.get('project')})")
    check(s.get("state") == "stopped", "state: stopped")

    print("2) live picture")
    ui("POST", "/ui/pc/Phone/live", {"on": True})
    a = cmd("shot", every=1.5)
    check(a.get("ok"), f"shot command answered ({a.get('msg')})")
    sh = wait_for(lambda: state().get("shot_time"), 20)
    check(bool(sh), "a screen picture arrived")
    if sh:
        img = ui("GET", "/ui/pc/Phone/shot.jpg", raw=True)
        check(img[:2] == b"\xff\xd8" and len(img) > 5000, f"picture is a JPEG ({len(img) // 1024} KB)")
        open(os.path.join(OUT, "8_server_live_picture.jpg"), "wb").write(img)

    print("3) start / stop from the server")
    a = cmd("start")
    check(a.get("ok"), f"start: {a.get('msg')}")
    check(bool(wait_for(lambda: state()["state"] == "running", 15)), "state running")
    check(bool(wait_for(lambda: state()["vars"].get("n") == "1", 15)), "step ran on the phone (n = 1)")
    time.sleep(2)
    a = cmd("stop")
    check(a.get("ok"), f"stop: {a.get('msg')}")
    check(bool(wait_for(lambda: state()["state"] == "stopped", 15)), "state stopped")

    print("4) remote taps and keys")
    a = cmd("key", key="Home")
    check(a.get("ok"), f"key Home: {a.get('msg')}")
    time.sleep(2)
    a = cmd("click", fx=0.5, fy=0.5)
    check(a.get("ok"), f"tap: {a.get('msg')}")
    a = cmd("key", key="ctrl+shift+t")
    check(not a.get("ok"), f"PC-only key refused: {a.get('msg')}")

    print("5) variables and files")
    a = cmd("set_var", name="n", value="7")
    check(a.get("ok"), f"set_var: {a.get('msg')}")
    check(bool(wait_for(lambda: state()["vars"].get("n") == "7", 20)), "n = 7 shown")
    a = cmd("get_file", path="projects/Test.json")
    check(a.get("ok"), f"get_file: {a.get('msg')}")
    f = wait_for(lambda: ui("GET", "/ui/pc/Phone/file?path=projects/Test.json").get("text"), 10)
    proj = json.loads(f) if f else {}
    check(proj.get("seqs", [{}])[0].get("name") == "Server test", "project file came back")
    if proj:
        proj["seqs"][0]["name"] = "Edited on server"
        a = cmd("put_file", path="projects/Test.json", text=json.dumps(proj))
        check(a.get("ok"), f"put_file: {a.get('msg')}")
    a = cmd("get_file", path="../../etc/hosts")
    check(not a.get("ok"), f"other files refused: {a.get('msg')}")
    check(bool(wait_for(lambda: state().get("sequence") == "Edited on server", 20)), "edited project in use")

    print("5b) ▶ run one step from the server")
    a = cmd("run_step", delay=0, step={"type": "wait", "name": "test wait", "amin": 6, "amax": 6})
    check(a.get("ok"), f"run_step: {a.get('msg')}")
    check(bool(wait_for(lambda: state()["state"] == "running", 5)), "the step is running (server sees it)")
    a2 = cmd("run_step", path=[1], one_based=True)
    check(not a2.get("ok"), f"no second run meanwhile: {a2.get('msg')}")
    time.sleep(2)
    check(bool(wait_for(lambda: state()["state"] == "stopped", 20)), "stops after the step")
    a = cmd("run_step", delay=0, path=[1], one_based=True)
    check(a.get("ok"), f"run step number 1: {a.get('msg')}")
    time.sleep(3)
    wait_for(lambda: state()["state"] == "stopped", 20)
    a = cmd("run_step", delay=0, step={"type": "read", "name": "Read the screen", "whole": True,
                                       "mmode": "contains", "pattern": ""})
    check(a.get("ok"), f"run a Read step: {a.get('msg')}")
    rr = wait_for(lambda: (lambda r: r if r.get("title") else None)(
        ui("GET", f"/ui/pc/Phone/runresult?id={a.get('id')}")), 30)
    check(bool(rr), "📋 run report came back from the phone")
    if rr:
        check(len(rr.get("reads", [])) >= 1 and len(rr["reads"][0].get("text", "")) > 5,
              f"report shows the text it read ({len(rr.get('reads', [{}])[0].get('text', ''))} letters)")
        check(len(rr.get("pic", "")) > 5000, "report has the screen after")
    a = cmd("run_step", path=[9], one_based=True)
    check(not a.get("ok"), f"step 9 does not exist: {a.get('msg')}")

    print("6) HD picture")
    a = cmd("shot", hd=True)
    check(a.get("ok"), f"HD: {a.get('msg')}")
    if a.get("ok"):
        hd = ui("GET", "/ui/pc/Phone/hd.jpg", raw=True)
        open(os.path.join(OUT, "9_server_hd.jpg"), "wb").write(hd)
        check(len(hd) > 8000, f"HD picture {len(hd) // 1024} KB")

    print("7) the server page for a phone")
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            br = p.chromium.launch()
            pg = br.new_page(viewport={"width": 1280, "height": 1000})
            pg.goto(B + "/login")
            pg.fill("input[name=password]", "pw123")
            pg.press("input[name=password]", "Enter")
            pg.wait_for_timeout(1000)
            pg.goto(B + "/pc/Phone")
            pg.wait_for_timeout(4000)
            pg.screenshot(path=os.path.join(OUT, "10_server_phone_page.png"))
            check(pg.is_visible("text=◀ Back") and not pg.is_visible("text=♻ Restart app"),
                  "phone keys shown, PC-only buttons hidden")
            pg.evaluate("lastRun(NAME)")
            pg.wait_for_timeout(1500)
            check(pg.is_visible(".rp"), "📋 result popup opens on the server page")
            pg.screenshot(path=os.path.join(OUT, "12_server_run_result.png"))
            br.close()
    except ImportError:
        print("(playwright not installed - page picture skipped)")
finally:
    srv.terminate()

print("SERVER TEST " + ("PASSED" if fails == 0 else f"FAILED ({fails})"))
sys.exit(1 if fails else 0)
