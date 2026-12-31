#!/bin/bash
# ☁ Server PC: a virtual screen, a small window manager, then KeyPresser.
export DISPLAY=:99 HOME=/data
rm -f /tmp/.X99-lock
Xvfb :99 -screen 0 "${KP_SCREEN:-1366x768x24}" -nolisten tcp -ac +extension RECORD &
for i in $(seq 1 100); do xdpyinfo -display :99 >/dev/null 2>&1 && break; sleep 0.1; done
xdpyinfo -display :99 >/dev/null 2>&1 && echo "screen :99 ready" || echo "✖ virtual screen did not start"
# desktop: a taskbar with 🌐 Chrome and ⌨ KeyPresser buttons, and the same
# two on a right-click of the desktop
mkdir -p /data/.fluxbox
cat > /data/.fluxbox/init <<'EOF3'
session.screen0.toolbar.visible: true
session.screen0.toolbar.placement: BottomCenter
session.screen0.toolbar.widthPercent: 100
session.screen0.toolbar.height: 34
session.screen0.toolbar.autoHide: false
session.screen0.toolbar.layer: Dock
session.screen0.toolbar.tools: button.chrome, button.kp, iconbar, clock
session.screen0.toolbar.button.chrome.label: \ Chrome \
session.screen0.toolbar.button.chrome.commands: Exec bash /app/open-chrome.sh
session.screen0.toolbar.button.kp.label: \ KeyPresser \
session.screen0.toolbar.button.kp.commands: Exec bash /app/show-app.sh
session.screen0.iconbar.mode: {static groups} (workspace)
session.screen0.iconbar.usePixmap: false
session.screen0.strftimeFormat: %H:%M
session.screen0.workspaces: 1
session.screen0.defaultDeco: NORMAL
session.menuFile: /data/.fluxbox/menu
session.styleFile: /usr/share/fluxbox/styles/Emerge
EOF3
cat > /data/.fluxbox/menu <<'EOF3'
[begin] (Server PC)
  [exec] (Chrome) {bash /app/open-chrome.sh}
  [exec] (KeyPresser) {bash /app/show-app.sh}
[end]
EOF3
fluxbox >/dev/null 2>&1 &
xsetroot -solid "#334155" 2>/dev/null
# 🖥 Live browser: VNC on the virtual screen -> noVNC web page on port 6080
if [ -n "${KP_VNC_PASS:-}" ]; then
  mkdir -p /data/.vnc && x11vnc -storepasswd "$KP_VNC_PASS" /data/.vnc/pass >/dev/null 2>&1
  (while true; do x11vnc -display :99 -rfbport 5900 -localhost -forever -shared \
      -rfbauth /data/.vnc/pass -noxdamage -quiet -nopw >/dev/null 2>&1; sleep 1; done) &
  (while true; do websockify --web /usr/share/novnc 6080 127.0.0.1:5900 >/dev/null 2>&1; sleep 1; done) &
fi
# Tk (the app's window) crashes on colour emoji fonts (old libXft), so the
# app gets a font list without them; Chrome still gets colour emoji.
cat > /tmp/fonts-tk.conf <<'EOF2'
<?xml version="1.0"?><!DOCTYPE fontconfig SYSTEM "fonts.dtd">
<fontconfig><include ignore_missing="yes">/etc/fonts/fonts.conf</include>
<selectfont><rejectfont><glob>*Color*Emoji*</glob><pattern><patelt name="color"><bool>true</bool></patelt></pattern></rejectfont></selectfont>
</fontconfig>
EOF2
cd /data
# keep the box (screen + live browser) up even if the app stops;
# the app's errors go to the log (📄 Log) and /data/app.log
while true; do
  cp -f /app/KeyPresser.py /app/kp_linux.py /data/
  echo "=== app start $(date)" | tee -a /data/app.log
  FONTCONFIG_FILE=/tmp/fonts-tk.conf python3 -u -X faulthandler kp_linux.py >> /data/app.log 2>&1
  rc=$?
  grep -v 'dbus\|ERROR:.*component' /data/app.log | tail -n 40
  tail -c 200000 /data/app.log > /data/app.log.tmp && mv -f /data/app.log.tmp /data/app.log
  echo "=== app stopped (code $rc) - starting again in 10 s"
  sleep 10
done
