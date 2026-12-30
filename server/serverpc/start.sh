#!/bin/bash
# ☁ Server PC: a virtual screen, a small window manager, then KeyPresser.
export DISPLAY=:99 HOME=/data
rm -f /tmp/.X99-lock
Xvfb :99 -screen 0 "${KP_SCREEN:-1366x768x24}" -nolisten tcp -ac &
for i in $(seq 1 50); do xdpyinfo -display :99 >/dev/null 2>&1 && break; sleep 0.1; done
fluxbox >/dev/null 2>&1 &
xsetroot -solid "#334155" 2>/dev/null
# 🖥 Live browser: VNC on the virtual screen -> noVNC web page on port 6080
if [ -n "${KP_VNC_PASS:-}" ]; then
  mkdir -p /data/.vnc && x11vnc -storepasswd "$KP_VNC_PASS" /data/.vnc/pass >/dev/null 2>&1
  (while true; do x11vnc -display :99 -rfbport 5900 -localhost -forever -shared \
      -rfbauth /data/.vnc/pass -noxdamage -quiet -nopw >/dev/null 2>&1; sleep 1; done) &
  (while true; do websockify --web /usr/share/novnc 6080 127.0.0.1:5900 >/dev/null 2>&1; sleep 1; done) &
fi
cp -f /app/KeyPresser.py /app/kp_linux.py /data/
cd /data
exec python3 kp_linux.py
