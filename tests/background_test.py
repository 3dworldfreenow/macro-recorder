"""🚀 / 🌙: start hidden, a second start shows it, closing keeps it running,
start with Windows (HKCU Run)."""
import ctypes
import ctypes.wintypes as wt
import json
import os
import shutil
import subprocess
import sys
import time
import winreg

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
W = os.path.join(os.environ.get("TEMP", "C:\\Temp"), "kpbg")
shutil.rmtree(W, ignore_errors=True)
APP = os.path.join(W, "app")
shutil.copytree(os.path.join(ROOT, "dist", "KeyPresser"), APP)
EXE = os.path.join(APP, "KeyPresser.exe")
with open(os.path.join(APP, "keypresser_settings.json"), "w") as f:
    json.dump({"bg_close": True, "ui": "classic", "ui_set": True}, f)
env = dict(os.environ, KP_CLASSIC="1", LOCALAPPDATA=os.path.join(W, "lad"))
u = ctypes.windll.user32
fails = 0


def check(ok, what):
    global fails
    print(("✔ " if ok else "FAIL: ") + what, flush=True)
    fails += 0 if ok else 1


def windows(pid):
    out = []

    @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def cb(h, _):
        p = wt.DWORD()
        u.GetWindowThreadProcessId(h, ctypes.byref(p))
        if p.value == pid and u.IsWindowVisible(h):
            n = ctypes.create_unicode_buffer(200)
            u.GetWindowTextW(h, n, 200)
            if n.value:
                out.append((h, n.value))
        return True
    u.EnumWindows(cb, 0)
    return out


def wait(fn, secs):
    t = time.time()
    while time.time() - t < secs:
        if fn():
            return True
        time.sleep(0.5)
    return False


first = subprocess.Popen([EXE, "--background"], env=env)
time.sleep(8)
check(first.poll() is None, "started hidden with --background and runs")
check(not windows(first.pid), f"no window is shown ({windows(first.pid)})")
check(os.path.exists(os.path.join(W, "lad", "KeyPresser", "instance.json")),
      "it listens for a second start")
second = subprocess.Popen([EXE], env=env)
try:
    second.wait(20)
    check(True, f"a second start ends at once (code {second.returncode})")
except subprocess.TimeoutExpired:
    check(False, "a second start should end at once")
    second.kill()
check(wait(lambda: windows(first.pid), 10),
      f"…and the first one shows its window ({windows(first.pid)})")
for h, _ in windows(first.pid):
    u.PostMessageW(h, 0x0010, 0, 0)                     # WM_CLOSE
time.sleep(3)
check(first.poll() is None and not windows(first.pid),
      "closing the window keeps it running in the back")
subprocess.Popen([EXE], env=env).wait(20)
check(wait(lambda: windows(first.pid), 10), "opening it again shows it")
first.kill()

subprocess.run([EXE, "--set-autostart", "on"], env=env, timeout=30)
time.sleep(1)
try:
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                        r"Software\Microsoft\Windows\CurrentVersion\Run") as k:
        v = winreg.QueryValueEx(k, "KeyPresser")[0]
except OSError:
    v = ""
check(EXE.lower() in v.lower() and "--background" in v,
      f"🚀 start with Windows is saved ({v})")
subprocess.run([EXE, "--set-autostart", "off"], env=env, timeout=30)
time.sleep(1)
try:
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                        r"Software\Microsoft\Windows\CurrentVersion\Run") as k:
        winreg.QueryValueEx(k, "KeyPresser")
    gone = False
except OSError:
    gone = True
check(gone, "…and can be turned off again")
if fails:
    sys.exit(f"{fails} background checks failed")
print("BACKGROUND TEST PASSED")
