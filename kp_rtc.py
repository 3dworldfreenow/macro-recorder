"""🚀 Fast live screen for the KeyPresser PC app (WebRTC).

The website asks for it ("cam_start" with src "screen"); this PC sends its
screen as live video straight to the browser. The server only passes the
short setup messages (/api/cam/<sid>/recv|send). Nothing is recorded.

Needs: aiortc + av (+ numpy). Used by KeyPresser.py; kept separate so the app
still runs (with picture live view) when these are missing.
"""
import asyncio
import threading
import time

QUALITY = {                     # max width, frames per second, max bitrate
    "low": (960, 12, 800_000),
    "mid": (1366, 20, 2_000_000),
    "high": (1920, 30, 4_000_000),
}
MAX_SECS = 6 * 3600


def available():
    try:
        import aiortc  # noqa: F401
        import av  # noqa: F401
        import numpy  # noqa: F401
        return True, ""
    except Exception as e:
        return False, f"fast video is not in this build ({e})"


def _raise_vp8_limits(max_bps):
    """aiortc keeps VP8 at 1.5 Mbit/s by default - too low for sharp text."""
    try:
        from aiortc.codecs import vpx
        vpx.MAX_BITRATE = max(getattr(vpx, "MAX_BITRATE", 0), max_bps)
        vpx.DEFAULT_BITRATE = max(getattr(vpx, "DEFAULT_BITRATE", 0),
                                  max_bps // 2)
    except Exception:
        pass
    try:
        from aiortc.codecs import h264
        h264.MAX_BITRATE = max(getattr(h264, "MAX_BITRATE", 0), max_bps)
        h264.DEFAULT_BITRATE = max(getattr(h264, "DEFAULT_BITRATE", 0),
                                   max_bps // 2)
    except Exception:
        pass


def _make_track(grab, q):
    import fractions
    import av
    import numpy as np
    from aiortc import MediaStreamTrack

    class ScreenTrack(MediaStreamTrack):
        kind = "video"

        def __init__(self):
            super().__init__()
            self.q = q
            self.t0 = None
            self.n = 0
            self.frames = 0

        async def recv(self):
            maxw, fps, _ = QUALITY.get(self.q, QUALITY["mid"])
            if self.t0 is None:
                self.t0 = time.time()
            self.n += 1
            wait = self.t0 + self.n / fps - time.time()
            if wait > 0:
                await asyncio.sleep(wait)
            else:
                if wait < -1:                      # fell behind: catch up
                    self.t0 = time.time() - self.n / fps
            loop = asyncio.get_running_loop()
            buf, w, h = await loop.run_in_executor(None, grab, maxw)
            arr = np.frombuffer(buf, np.uint8).reshape(h, w, 4)
            w2, h2 = w - w % 2, h - h % 2          # video needs even sizes
            if (w2, h2) != (w, h):
                arr = arr[:h2, :w2]
            fr = av.VideoFrame.from_ndarray(np.ascontiguousarray(arr),
                                            format="bgra")
            fr.pts = int((time.time() - self.t0) * 90000)
            fr.time_base = fractions.Fraction(1, 90000)
            self.frames += 1
            return fr

    return ScreenTrack()


class Session:
    """One live screen session. http(method, path, body) -> dict (signed);
    grab(max_width) -> (bgra_bytes, w, h); log(text)."""

    def __init__(self, sid, ice, http, grab, q="mid", log=print):
        self.sid, self.ice, self.http, self.grab = sid, ice or [], http, grab
        self.q = q if q in QUALITY else "mid"
        self.log = log
        self.stopped = threading.Event()
        self.loop = None
        self.thread = None
        self.track = None
        self.state = "starting"

    # ---- outside API (any thread)
    def start(self):
        self.thread = threading.Thread(target=self._run, daemon=True,
                                       name="kp fast screen")
        self.thread.start()

    def stop(self, bye=False):
        if bye:
            self._send({"type": "bye"})
        self.stopped.set()

    # ---- inside
    def _send(self, m):
        try:
            self.http("POST", f"/api/cam/{self.sid}/send", m)
        except Exception as e:
            self.log(f"fast video: send failed ({e})")

    def _run(self):
        try:
            asyncio.run(self._main())
        except Exception as e:
            self.log(f"fast video stopped: {e}")
            self._send({"type": "state", "err": str(e)})
        finally:
            self.state = "stopped"
            self.stopped.set()

    async def _main(self):
        from aiortc import (RTCConfiguration, RTCIceServer,
                            RTCPeerConnection, RTCSessionDescription)
        from aiortc.sdp import candidate_from_sdp
        _raise_vp8_limits(QUALITY["high"][2])
        servers = []
        for s in self.ice:
            urls = s.get("urls") or s.get("url")
            if urls:
                servers.append(RTCIceServer(urls=urls,
                                            username=s.get("username"),
                                            credential=s.get("credential")))
        pc = RTCPeerConnection(RTCConfiguration(iceServers=servers))
        self.track = _make_track(self.grab, self.q)
        loop = asyncio.get_running_loop()
        self.loop = loop
        t_end = time.time() + MAX_SECS

        @pc.on("connectionstatechange")
        async def _st():
            self.state = pc.connectionState
            if pc.connectionState in ("failed", "closed"):
                self.stopped.set()

        self._send({"type": "state", "msg": "screen on", "src": "screen"})
        after = 0
        answered = False
        try:
            while not self.stopped.is_set() and time.time() < t_end:
                try:
                    r = await loop.run_in_executor(
                        None, lambda: self.http(
                            "GET", f"/api/cam/{self.sid}/recv?after={after}"
                            f"&wait={'5' if answered else '2'}", None))
                except Exception as e:
                    self.log(f"fast video: {e}")
                    await asyncio.sleep(1.5)
                    continue
                if r.get("ended"):
                    break
                after = r.get("n", after)
                for m in r.get("msgs", []):
                    t = m.get("type")
                    if t == "offer" and not answered:
                        await pc.setRemoteDescription(
                            RTCSessionDescription(m["sdp"], "offer"))
                        for tr in pc.getTransceivers():
                            if tr.kind == "video":
                                tr.direction = "sendonly"
                                tr.sender.replaceTrack(self.track)
                            else:
                                tr.direction = "inactive"
                        ans = await pc.createAnswer()
                        await pc.setLocalDescription(ans)
                        self._send({"type": "answer",
                                    "sdp": pc.localDescription.sdp})
                        answered = True
                    elif t == "cand" and m.get("c"):
                        c = m["c"]
                        s = (c.get("candidate") or "").strip()
                        if not s:
                            continue
                        if s.startswith("candidate:"):
                            s = s[len("candidate:"):]
                        try:
                            cand = candidate_from_sdp(s)
                            cand.sdpMid = c.get("sdpMid")
                            cand.sdpMLineIndex = c.get("sdpMLineIndex")
                            await pc.addIceCandidate(cand)
                        except Exception:
                            pass
                    elif t == "ctl" and m.get("q") in QUALITY:
                        self.q = self.track.q = m["q"]
                        self._send({"type": "state",
                                    "msg": f"quality {self.q}"})
                    elif t == "bye":
                        self.stopped.set()
        finally:
            try:
                await pc.close()
            except Exception:
                pass
