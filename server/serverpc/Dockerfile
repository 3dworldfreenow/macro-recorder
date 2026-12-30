# ☁ KeyPresser Server PC: Ubuntu + Google Chrome + virtual screen + Python
FROM ubuntu:22.04
ENV DEBIAN_FRONTEND=noninteractive TZ=Asia/Kolkata LANG=C.UTF-8
RUN apt-get update && apt-get install -y --no-install-recommends \
      python3 python3-pip python3-tk python3-xlib python3-evdev python3-six xvfb x11-utils x11-xserver-utils \
      fluxbox xclip xdotool tesseract-ocr tesseract-ocr-eng tesseract-ocr-hin \
      fonts-noto-core fonts-noto-color-emoji fonts-dejavu wget ca-certificates \
      gnupg tzdata dbus-x11 x11vnc novnc python3-websockify \
 && wget -q -O /tmp/chrome.deb https://dl.google.com/linux/direct/google-chrome-stable_current_amd64.deb \
 && apt-get install -y /tmp/chrome.deb && rm -f /tmp/chrome.deb \
 && rm -rf /var/lib/apt/lists/*
RUN mkdir -p /data /tmp/.X11-unix && chmod 777 /data && chmod 1777 /tmp/.X11-unix && pip3 install --no-cache-dir --no-deps pynput && pip3 install --no-cache-dir pillow numpy opencv-python-headless pytesseract && python3 -c "import PIL, cv2, numpy, pytesseract, evdev, Xlib"
WORKDIR /data
CMD ["bash", "/app/start.sh"]
