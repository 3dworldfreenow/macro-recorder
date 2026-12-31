"""☁ Server PC pages on the server, with a stand-in for the root helper.
Run: python3 tests/serverpc_server_test.py"""
import io
import json
import os
import stat
import sys
import tarfile
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
tmp = tempfile.mkdtemp()
log = os.path.join(tmp, "helper.log")
helper = os.path.join(tmp, "kp-serverpc")
with open(helper, "w") as f:
    f.write(f"""#!/bin/bash
echo "$@" >> {log}
case "$1" in
 version) echo 1;;
 info) echo mem_total=11000; echo mem_free=9000; echo swap=4095; echo image=2026-12-31T10:00:00;;
 status) echo "running 2026-12-31"; echo "812MiB / 3GiB 4%";;
 logs) echo "app started";;
 *) echo "did $1 $2 $3";;
esac
""")
os.chmod(helper, 0o755)
os.environ.update(KP_SPC_HELPER=helper, KP_DATA=os.path.join(tmp, "data"),
                  KP_ADMIN_PASSWORD="pw", KP_NO_UPDATE_LOOP="1")
sys.path.insert(0, os.path.join(ROOT, "server"))
import server as S  # noqa: E402

S.SPC_APP = os.path.join(tmp, "serverpc")
# a release file like the one CI makes
buf = io.BytesIO()
with tarfile.open(fileobj=buf, mode="w:gz") as tf:
    for n in S.SPC_FILES:
        src = os.path.join(ROOT, "server", "serverpc", n)
        if n == "KeyPresser.py":
            src = os.path.join(ROOT, "KeyPresser.py")
        if n == "start.sh":                 # as the Windows build packs it
            b = open(src, "rb").read().replace(b"\n", b"\r\n")
            ti = tarfile.TarInfo("serverpc/start.sh")
            ti.size = len(b)
            tf.addfile(ti, io.BytesIO(b))
            continue
        tf.add(src, arcname="serverpc/" + n)
    evil = tarfile.TarInfo("../../evil.sh")
    evil.size = 4
    tf.addfile(evil, io.BytesIO(b"bad\n"))
S._get_url = lambda url, timeout=30: buf.getvalue()

c = S.app.test_client()
c.post("/login", data={"password": "pw"})
r = c.post("/ui/serverpc/files", json={}).get_json()
print(r)
assert r["ok"], r
assert not os.path.exists(os.path.join(tmp, "evil.sh"))
assert b"\r" not in open(os.path.join(S.SPC_APP, "start.sh"), "rb").read()
assert os.stat(os.path.join(S.SPC_APP, "start.sh")).st_mode & stat.S_IXUSR

d = c.get("/ui/serverpc").get_json()
assert d["ready"] and d["helper"] == "1" and all(d["files"].values()), d
assert d["info"]["mem_free"] == ["9000"]

r = c.post("/ui/serverpc/add", json={"name": "Cloud 1",
                                     "url": "https://press.opirsys.com"}
           ).get_json()
assert r["ok"], r
import time  # noqa: E402
time.sleep(0.5)
env = open(os.path.join(S.SPC_ROOT, "cloud-1", "kp.env")).read()
assert "KP_URL=https://press.opirsys.com" in env and "KP_TOKEN=kp_" in env
assert oct(os.stat(os.path.join(S.SPC_ROOT, "cloud-1", "kp.env"))
           .st_mode)[-3:] == "600"
assert "start cloud-1" in open(log).read()
# the new PC is a normal PC in the list (and its token works)
assert any(p["name"] == "Cloud 1" for p in c.get("/ui/pcs").get_json())
assert not c.post("/ui/serverpc/add", json={"name": "Cloud 1",
                  "url": "https://x.in"}).get_json()["ok"]
assert not c.post("/ui/serverpc/add", json={"name": "Bad",
                  "url": "javascript:alert(1)"}).get_json()["ok"]

os.makedirs(os.path.join(S.SPC_ROOT, "cloud-1", "chrome", "gmail-deepak"))
open(os.path.join(S.SPC_ROOT, "cloud-1", "chrome", "gmail-deepak",
                  "Preferences"), "w").write("{}")
d = c.get("/ui/serverpc").get_json()
p = d["pcs"][0]
assert p["profiles"] == ["gmail-deepak"] and p["status"].startswith(
    "running"), p

env = open(os.path.join(S.SPC_ROOT, "cloud-1", "kp.env")).read()
assert "KP_VNC_PORT=6101" in env and len(
    env.split("KP_VNC_PASS=")[1].split()[0]) == 8, env
assert c.get("/serverpc/view/Cloud 1").status_code == 503   # no secret yet
open(os.path.join(S.SPC_ROOT, "vnc_secret"), "w").write("abc123")
v = c.get("/serverpc/view/Cloud 1")
assert v.status_code == 200 and "kpvnc=abc123" in v.headers["Set-Cookie"]
assert "Path=/kpvnc" in v.headers["Set-Cookie"]
assert "/kpvnc/6101/vnc.html?path=kpvnc%2F6101%2Fwebsockify" in v.data.decode()
assert "🖥 Live browser" in c.get("/pc/Cloud 1").data.decode()
c2 = S.app.test_client()
assert c2.get("/serverpc/view/Cloud 1").status_code in (302, 401)
r = c.post("/ui/serverpc/login", json={"name": "Cloud 1",
                                       "profile": "gmail-deepak"}).get_json()
assert r["ok"], r
assert not c.post("/ui/serverpc/login", json={
    "name": "Cloud 1", "profile": "x; rm -rf /"}).get_json()["ok"]
assert "login cloud-1 gmail-deepak" in open(log).read()
r = c.post("/ui/serverpc/restart", json={"name": "Cloud 1", "mem": "4g"}
           ).get_json()
time.sleep(0.3)
assert "KP_MEM=4g" in open(os.path.join(S.SPC_ROOT, "cloud-1",
                                        "kp.env")).read()
r = c.post("/ui/serverpc/screen", json={"name": "Cloud 1", "size": "phone"}
           ).get_json()
assert r["ok"], r
time.sleep(0.3)
assert "KP_SCREEN=720x1600x24" in open(os.path.join(S.SPC_ROOT, "cloud-1",
                                                   "kp.env")).read()
assert c.get("/ui/serverpc").get_json()["pcs"][0]["screen"] == "720x1600"
assert not c.post("/ui/serverpc/screen", json={"name": "Cloud 1",
                  "size": "99x99; rm"}).get_json()["ok"]
assert c.post("/ui/serverpc/logs", json={"name": "Cloud 1"}).get_json()[
    "logs"] == "app started"
assert not c.post("/ui/serverpc/remove", json={"name": "Cloud 1",
                  "code": "1"}).get_json()["ok"]
assert c.post("/ui/serverpc/remove", json={"name": "Cloud 1",
              "code": "8989"}).get_json()["ok"]
assert "remove cloud-1" in open(log).read()
assert not c.get("/ui/serverpc").get_json()["pcs"]
html = c.get("/serverpc").data.decode()
assert "☁ Server PC" in html and "{{" not in html
assert "/serverpc" in c.get("/").data.decode()
print(open(log).read())
print("SERVER PC SERVER OK")
