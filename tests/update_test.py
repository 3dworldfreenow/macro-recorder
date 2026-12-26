"""In-app update test: an old copy updates itself from a local 'GitHub'
and starts again. Checks both the folder (zip) and the single .exe."""
import functools
import http.server
import json
import os
import shutil
import subprocess
import sys
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
W = os.path.join(os.environ.get("TEMP", "C:\\Temp"), "kpu")
shutil.rmtree(W, ignore_errors=True)
SRV = os.path.join(W, "srv")
os.makedirs(SRV)
shutil.copy(os.path.join(ROOT, "KeyPresser.zip"), SRV)
shutil.copy(os.path.join(ROOT, "dist1", "KeyPresser.exe"), SRV)
with open(os.path.join(SRV, "version.json"), "w") as f:
    json.dump({"build": 999999, "notes": "test"}, f)
h = functools.partial(http.server.SimpleHTTPRequestHandler, directory=SRV)
httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 8765), h)
threading.Thread(target=httpd.serve_forever, daemon=True).start()
fails = 0


def check(ok, what):
    global fails
    print(("✔ " if ok else "FAIL: ") + what, flush=True)
    fails += 0 if ok else 1


def run(name, exe):
    started = os.path.join(W, name + "_started.txt")
    folder = os.path.dirname(exe)
    os.makedirs(os.path.join(folder, "projects"), exist_ok=True)
    keep = os.path.join(folder, "projects", "my project.json")
    with open(keep, "w") as f:
        f.write('{"keep": true}')
    os.utime(exe, (978307200, 978307200))               # make it look old
    env = dict(os.environ, KP_UPDATE_URL="http://127.0.0.1:8765",
               KP_STARTED_FILE=started)
    t0 = time.time()
    subprocess.Popen([exe, "--no-settings", "--self-update"], env=env)
    lines = []
    while time.time() - t0 < 120:
        if os.path.exists(started):
            lines = open(started).read().split("\n")
            lines = [x for x in lines if x.strip()]
            if len(lines) >= 2:
                break
        time.sleep(1)
    print(f"   {name}: started lines {lines} after {time.time() - t0:.0f}s")
    check(len(lines) >= 2 and lines[0].split()[0] != lines[1].split()[0],
          f"{name}: closed and started again by itself")
    check(os.path.getmtime(exe) > 1e9 + 1e8, f"{name}: new KeyPresser.exe "
          "is in place")
    check(os.path.exists(keep) and "keep" in open(keep).read(),
          f"{name}: projects are kept")
    if lines:
        pid = lines[-1].split()[0]
        subprocess.call(["taskkill", "/F", "/T", "/PID", pid],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(2)


app = os.path.join(W, "app")
shutil.copytree(os.path.join(ROOT, "dist", "KeyPresser"), app)
run("folder", os.path.join(app, "KeyPresser.exe"))
one = os.path.join(W, "one")
os.makedirs(one)
shutil.copy(os.path.join(ROOT, "dist1", "KeyPresser.exe"), one)
run("single exe", os.path.join(one, "KeyPresser.exe"))
httpd.shutdown()
if fails:
    sys.exit(f"{fails} update checks failed")
print("UPDATE TEST PASSED")
