#!/bin/bash
# ☁ Server PC: a virtual screen, a small window manager, then KeyPresser.
export DISPLAY=:99 HOME=/data
rm -f /tmp/.X99-lock
Xvfb :99 -screen 0 "${KP_SCREEN:-1366x768x24}" -nolisten tcp -ac &
for i in $(seq 1 50); do xdpyinfo -display :99 >/dev/null 2>&1 && break; sleep 0.1; done
fluxbox >/dev/null 2>&1 &
xsetroot -solid "#334155" 2>/dev/null
cp -f /app/KeyPresser.py /app/kp_linux.py /data/
cd /data
exec python3 kp_linux.py
