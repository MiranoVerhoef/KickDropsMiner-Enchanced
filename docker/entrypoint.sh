#!/bin/sh
# Start the virtual screen, the optional browser viewer, then the web server.
set -e

mkdir -p "$KDM_DATA_DIR" "$HOME"
rm -f /tmp/.X99-lock /tmp/.X11-unix/X99

Xvfb :99 -screen 0 "${KDM_SCREEN:-1600x900x24}" -nolisten tcp -ac >/tmp/xvfb.log 2>&1 &
for _ in 1 2 3 4 5 6 7 8 9 10; do
  [ -e /tmp/.X11-unix/X99 ] && break
  sleep 0.5
done

if [ "${KDM_VNC:-1}" = "1" ]; then
  # Only reachable inside the container; the web server passes it through at /vnc/,
  # behind KDM_WEB_PASSWORD, so it needs no password of its own.
  x11vnc -display :99 -forever -shared -localhost -rfbport 5900 -quiet -nopw >/tmp/x11vnc.log 2>&1 &
  websockify 127.0.0.1:6080 localhost:5900 >/tmp/novnc.log 2>&1 &
fi

exec python /app/docker/web/server.py
