"""🚀 Fast live screen end to end: real server, the PC side = kp_rtc.Session
(the same code the PC app runs) with a moving test screen, the viewer = the
real PC page in Chrome. Checks video arrives smoothly, quality change, stop."""
import base64
import hashlib
import hmac
import io
import json
import os
import secrets
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import kp_rtc  # noqa: E402

PORT = 5081
B = f"http://127.0.0.1:{PORT}"
data = tempfile.mkdtemp()
env = dict(os.environ, KP_DATA=data, KP_ADMIN_PASSWORD="pw",
           KP_NO_UPDATE_LOOP="1")
srvpy = os.path.join(ROOT, "server", "server.py")
tok = subprocess.check_output([sys.executable, srvpy, "--add-pc", "PC-1"],
                              env=env, text=True).strip().split()[-1]
srv = subprocess.Popen([sys.executable, srvpy, "--port", str(PORT)], env=env,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
time.sleep(3)
PID = hashlib.sha256(tok.encode()).hexdigest()[:16]


def signed(method, path, body=None):
    raw = json.dumps(body).encode() if body is not None else b""
    ts, nonce = str(int(time.time())), secrets.token_hex(8)
    msg = "\n".join([method, path, ts, nonce, hashlib.sha256(raw).hexdigest()])
    sig = hmac.new(tok.encode(), msg.encode(), hashlib.sha256).hexdigest()
    r = urllib.request.Request(B + path, method=method, data=raw or None,
                               headers={"Content-Type": "application/json",
                                        "X-KP-Id": PID, "X-KP-Time": ts,
                                        "X-KP-Nonce": nonce, "X-KP-Sig": sig})
    return json.loads(urllib.request.urlopen(r, timeout=30).read())


import numpy as np  # noqa: E402
W, H = 1366, 768
grabs = [0]


def grab(maxw):                   # a moving test screen (BGRA)
    grabs[0] += 1
    sc = min(1.0, maxw / W)
    w, h = int(W * sc), int(H * sc)
    a = np.zeros((h, w, 4), np.uint8)
    a[..., 0] = 200
    a[..., 3] = 255
    x = (grabs[0] * 8) % (w - 100)
    a[100:300, x:x + 100, 1] = 255
    return a.tobytes(), w, h


SESS = {}
GOT = []


def pc():                         # the PC's heartbeat + commands
    while True:
        try:
            r = signed("POST", "/api/hb", {"state": "idle", "version":
                                           "test"})
            for c in r.get("cmds", []):
                GOT.append(c)
                if c["cmd"] == "cam_start" and c.get("src") == "screen":
                    s = kp_rtc.Session(c["sid"], c.get("ice"), signed, grab,
                                       q=c.get("q", "mid"), log=print)
                    SESS["s"] = s
                    s.start()
                elif c["cmd"] == "cam_stop" and SESS.get("s"):
                    SESS["s"].stop()
        except Exception as e:
            print("hb", e)
        time.sleep(0.7)


threading.Thread(target=pc, daemon=True).start()


def check(c, what):
    print(("  ✔ " if c else "FAIL: ") + what, flush=True)
    if not c:
        srv.terminate()
        sys.exit(1)


from PIL import Image  # noqa: E402
bio = io.BytesIO()
Image.new("RGB", (W, H), "#334155").save(bio, "PNG")
png = base64.b64encode(bio.getvalue()).decode()
from playwright.sync_api import sync_playwright  # noqa: E402
exe = os.environ.get("KP_CHROME") or "/usr/bin/google-chrome"
try:
    with sync_playwright() as p:
        b = p.chromium.launch(executable_path=exe if os.path.exists(exe)
                              else None)
        pg = b.new_page(viewport={"width": 1100, "height": 900})
        pg.on("dialog", lambda d: (print("ALERT:", d.message), d.dismiss()))
        pg.goto(B + "/login")
        pg.fill("input[name=password]", "pw")
        pg.press("input[name=password]", "Enter")
        pg.goto(B + "/pc/PC-1")
        time.sleep(1.5)
        pg.evaluate("b=>{document.getElementById('screen').src="
                    "'data:image/png;base64,'+b}", png)
        time.sleep(0.5)
        pg.click("#fastbtn")
        pg.wait_for_function("()=>FV.v&&FV.v.videoWidth>0", timeout=40000)
        check(True, "🚀 the PC answered and live video arrived (%s)" %
              pg.evaluate("()=>FV.v.videoWidth+'x'+FV.v.videoHeight"))
        time.sleep(4)
        st = pg.evaluate("""async()=>{const r=await FV.pc.getStats();let o={};
          r.forEach(x=>{if(x.type=='inbound-rtp'&&x.kind=='video')o={fps:x.framesPerSecond,
          frames:x.framesDecoded,codec:x.codecId}});return o}""")
        print("   stats", st)
        check((st.get("fps") or 0) >= 10, f"smooth: {st.get('fps')} fps")
        check("FAST" in pg.inner_text("#fastbtn"), "button shows 🚀 FAST")
        box = pg.evaluate("()=>{const a=FV.v.getBoundingClientRect(),b="
                          "document.getElementById('screen')"
                          ".getBoundingClientRect();return [a.width,b.width,"
                          "getComputedStyle(FV.v).pointerEvents]}")
        check(abs(box[0] - box[1]) < 3 and box[2] == "none",
              f"video sits exactly on the screen picture, clicks go through "
              f"({box})")
        if os.environ.get("KP_SHOT"):
            pg.screenshot(path=os.environ["KP_SHOT"])
        pg.select_option("#fastq", "low")
        time.sleep(3)
        check(SESS["s"].q == "low", "quality change reached the PC")
        pg.click("#fastbtn")
        time.sleep(4)
        check(any(c["cmd"] == "cam_stop" for c in GOT), "stop sent cam_stop")
        check(SESS["s"].stopped.is_set(), "the PC side stopped")
        b.close()
    print("FAST SCREEN OK")
finally:
    srv.terminate()
