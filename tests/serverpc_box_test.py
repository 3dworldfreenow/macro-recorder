"""☁ Server PC end to end (Linux CI): the real server on this machine, the
app in the Docker box, commands from the website: online, ⏰ timer set +
cancel, run a step, open Chrome, show the app window. Saves screen*.png."""
import http.cookiejar
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PORT = 5077
B = f"http://127.0.0.1:{PORT}"
OUT = os.environ.get("KP_SHOTS", ROOT)


def check(c, what):
    print(("  ✔ " if c else "FAIL: ") + what, flush=True)
    if not c:
        logs()
        sys.exit(1)


def logs():
    print(subprocess.run("docker logs --tail 60 spcbox 2>&1 | grep -v dbus",
                         shell=True, capture_output=True, text=True).stdout)


data = tempfile.mkdtemp()
env = dict(os.environ, KP_DATA=data, KP_ADMIN_PASSWORD="pw",
           KP_NO_UPDATE_LOOP="1")
srvpy = os.path.join(ROOT, "server", "server.py")
tok = subprocess.check_output([sys.executable, srvpy, "--add-pc", "Cloud"],
                              env=env, text=True).strip().split()[-1]
srv = subprocess.Popen([sys.executable, srvpy, "--port", str(PORT)], env=env)
time.sleep(3)
box = tempfile.mkdtemp()
os.chmod(box, 0o777)
subprocess.run("docker rm -f spcbox >/dev/null 2>&1", shell=True)
subprocess.check_call([
    "docker", "run", "-d", "--name", "spcbox", "--user", "1000:1000",
    "--shm-size", "1g", "--cap-drop", "ALL", "--add-host",
    "host.docker.internal:host-gateway",
    "-e", "HOME=/data", "-e", f"KP_URL=http://host.docker.internal:{PORT}",
    "-e", f"KP_TOKEN={tok}", "-e", "KP_VNC_PASS=test1234",
    "-v", os.path.join(ROOT, "server", "serverpc") + ":/app:ro",
    "-v", box + ":/data", "kp-serverpc"])

cj = http.cookiejar.CookieJar()
op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
op.open(B + "/login", data=b"password=pw")


def ui(method, path, body=None):
    r = urllib.request.Request(B + path, method=method, data=json.dumps(
        body).encode() if body is not None else None,
        headers={"Content-Type": "application/json"})
    return json.loads(op.open(r, timeout=30).read())


def cmd(c, **kw):
    cid = ui("POST", "/ui/pc/Cloud/cmd", dict(cmd=c, **kw))["id"]
    for _ in range(600):
        a = ui("GET", f"/ui/pc/Cloud/ack/{cid}")
        if a.get("id"):
            return a
        time.sleep(0.05)
    return {}


def wait_for(fn, secs, what):
    end = time.time() + secs
    while time.time() < end:
        try:
            v = fn()
        except Exception:
            v = None
        if v:
            return v
        time.sleep(0.5)
    check(False, what)


def shot(name):
    subprocess.run(["docker", "exec", "spcbox", "python3", "-c",
                    "from PIL import ImageGrab; ImageGrab.grab(xdisplay="
                    f"':99').save('/data/{name}')"])
    try:
        import shutil
        shutil.copy(os.path.join(box, name), os.path.join(OUT, name))
    except OSError:
        pass


def state():
    return ui("GET", "/ui/pc/Cloud/state?live=1")


try:
    wait_for(lambda: any(p["name"] == "Cloud" and p.get("online")
                         for p in ui("GET", "/ui/pcs")), 90, "app online")
    check(True, "☁ the app in the box is online on the server")
    time.sleep(3)
    shot("screen1_start.png")
    a = cmd("start_later", minutes=30, awake=True)
    check(a.get("ok"), f"⏰ timer set from the website ({a.get('msg')})")
    wait_for(lambda: state().get("sched"), 20, "the server sees the timer")
    shot("screen2_timer.png")
    a = cmd("cancel_later")
    check(a.get("ok") and "cancelled" in str(a.get("msg")),
          f"⏰ cancel from the website ({a.get('msg')})")
    wait_for(lambda: state().get("sched") is None, 20, "timer gone")
    check(True, "timer gone on the server")
    a = cmd("run_step", delay=0, step={"type": "link", "url":
                                       "https://example.com",
                                       "browser": "Chrome"})
    check(a.get("ok"), f"▶ run one step: open Chrome ({a.get('msg')})")
    time.sleep(8)
    out = subprocess.run(["docker", "exec", "spcbox", "pgrep", "-f",
                          "chrome/chrome"], capture_output=True, text=True)
    check(out.stdout.strip() != "", "Chrome is running in the box")
    shot("screen3_chrome.png")
    subprocess.run(["docker", "exec", "spcbox", "bash", "/app/show-app.sh"])
    time.sleep(2)
    shot("screen4_app.png")
    print("SERVER PC BOX TEST PASSED")
finally:
    logs()
    srv.terminate()
