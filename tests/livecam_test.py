"""📷 Live camera end to end in real Chrome (WebRTC with fake camera + mic).
The real server; a stand-in phone page that does exactly what the Android
app must do (signed requests go through a tiny local signer). Checks: the
phone gets cam_start, video + sound arrive in the viewer, 🔄 camera switch
and 🎙 talk messages reach the phone, ⏹ Stop sends cam_stop."""
import hashlib
import hmac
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
PORT, RPORT = 5079, 5080
B = f"http://127.0.0.1:{PORT}"
data = tempfile.mkdtemp()
env = dict(os.environ, KP_DATA=data, KP_ADMIN_PASSWORD="pw",
           KP_NO_UPDATE_LOOP="1")
srvpy = os.path.join(ROOT, "server", "server.py")
tok = subprocess.check_output([sys.executable, srvpy, "--add-pc", "Phone"],
                              env=env, text=True).strip().split()[-1]
srv = subprocess.Popen([sys.executable, srvpy, "--port", str(PORT)], env=env)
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


CMDS = []


def hb():                                   # the phone's heartbeat
    while True:
        try:
            r = signed("POST", "/api/hb", {"android": True, "state": "idle"})
            CMDS.extend(r.get("cmds", []))
        except Exception as e:
            print("hb", e)
        time.sleep(1)


threading.Thread(target=hb, daemon=True).start()

PHONE = r"""<!doctype html><body><pre id=log></pre><script>
const L=t=>{document.getElementById('log').textContent+=t+'\n'};
window.got=[];let pc,after=0,sid;
async function J(u,b){const r=await fetch(u,{method:b?'POST':'GET',headers:{'Content-Type':'application/json'},body:b?JSON.stringify(b):undefined});return r.json()}
const send=m=>J('/send?sid='+sid,m);
(async()=>{let c;while(!c){const r=await J('/cmd');c=r.cmd;if(!c)await new Promise(x=>setTimeout(x,300))}
 sid=c.sid;L('cam_start '+c.cam+' '+c.q);
 const media=await navigator.mediaDevices.getUserMedia({video:{width:640,height:480},audio:true});
 pc=new RTCPeerConnection({iceServers:[]});
 pc.onicecandidate=e=>{if(e.candidate)send({type:'cand',c:e.candidate.toJSON()})};
 pc.ontrack=e=>{window.heard=e.track.kind};
 await send({type:'state',msg:'camera on',cam:c.cam});
 while(true){const r=await J('/recv?sid='+sid+'&after='+after);if(r.ended){window.ended=true;return}after=r.n;
  for(const m of r.msgs){window.got.push(m.type+(m.type=='ctl'?':'+JSON.stringify(m):''));
   if(m.type=='offer'){await pc.setRemoteDescription({type:'offer',sdp:m.sdp});
    for(const t of pc.getTransceivers()){const k=t.receiver.track.kind;
     const tr=media.getTracks().find(x=>x.kind==k);t.direction=k=='video'?'sendonly':'sendrecv';await t.sender.replaceTrack(tr)}
    const a=await pc.createAnswer();await pc.setLocalDescription(a);await send({type:'answer',sdp:pc.localDescription.sdp})}
   else if(m.type=='cand')await pc.addIceCandidate(m.c)}}})();
</script>"""

from flask import Flask, request, jsonify  # noqa: E402
relay = Flask("relay")


@relay.get("/")
def r_page():
    return PHONE


@relay.get("/cmd")
def r_cmd():
    for c in list(CMDS):
        if c.get("cmd") == "cam_start":
            CMDS.remove(c)
            return jsonify(cmd=c)
    return jsonify(cmd=None)


@relay.get("/recv")
def r_recv():
    return jsonify(signed("GET", f"/api/cam/{request.args['sid']}/recv?after="
                          f"{request.args.get('after', 0)}&wait=5"))


@relay.post("/send")
def r_send():
    return jsonify(signed("POST", f"/api/cam/{request.args['sid']}/send",
                          request.get_json()))


from werkzeug.serving import make_server  # noqa: E402
rs = make_server("127.0.0.1", RPORT, relay, threaded=True)
threading.Thread(target=rs.serve_forever, daemon=True).start()

ok = 0


def check(c, what):
    global ok
    print(("  ✔ " if c else "FAIL: ") + what, flush=True)
    if not c:
        srv.terminate()
        sys.exit(1)
    ok += 1


from playwright.sync_api import sync_playwright  # noqa: E402
exe = os.environ.get("KP_CHROME") or "/usr/bin/google-chrome"
try:
    with sync_playwright() as p:
        b = p.chromium.launch(executable_path=exe if os.path.exists(exe)
                              else None, args=[
            "--use-fake-ui-for-media-stream",
            "--use-fake-device-for-media-stream",
            "--autoplay-policy=no-user-gesture-required"])
        ctx = b.new_context(permissions=["camera", "microphone"])
        phone = ctx.new_page()
        phone.goto(f"http://127.0.0.1:{RPORT}/")
        view = ctx.new_page()
        view.on("console", lambda m: print("view:", m.text))
        view.goto(B + "/login")
        view.fill("input[name=password]", "pw")
        view.press("input[name=password]", "Enter")
        view.goto(B + "/cam/Phone")
        view.wait_for_function("()=>document.getElementById('v').videoWidth>0",
                               timeout=40000)
        check(True, "📷 the phone got cam_start and live video arrived "
              "(%s)" % view.evaluate("()=>{const v=document.getElementById('v');"
                                     "return v.videoWidth+'x'+v.videoHeight}"))
        aud = view.evaluate("()=>document.getElementById('v').srcObject"
                            ".getAudioTracks().length")
        check(aud == 1, "🔊 the phone's sound arrived too")
        time.sleep(3)
        check("live" in view.inner_text("#st"), "status says live")
        if os.environ.get("KP_SHOT"):
            view.screenshot(path=os.environ["KP_SHOT"])
        check("direct" in view.inner_text("#stats"),
              "stats: " + view.inner_text("#stats"))
        view.click("text=🔄")
        tb = view.query_selector("#talk").bounding_box()
        view.mouse.move(tb["x"] + 5, tb["y"] + 5)
        view.mouse.down()
        time.sleep(1.5)
        view.mouse.up()
        time.sleep(1.5)
        got = phone.evaluate("()=>window.got")
        check(any('"cam":"front"' in g for g in got), "🔄 switch reached the "
              "phone")
        check(any('"talk":true' in g for g in got) and any(
            '"talk":false' in g for g in got), "🎙 hold to talk reached the phone")
        check(phone.evaluate("()=>window.heard") == "audio",
              "the phone receives your voice track")
        view.click("#stopb")
        time.sleep(3)
        check(phone.evaluate("()=>!!window.ended"), "⏹ stop ended it on the "
              "phone side")
        time.sleep(2)
        check(any(c.get("cmd") == "cam_stop" for c in CMDS),
              "the phone got cam_stop")
        b.close()
    print(f"LIVE CAMERA OK ({ok} checks)")
finally:
    srv.terminate()
