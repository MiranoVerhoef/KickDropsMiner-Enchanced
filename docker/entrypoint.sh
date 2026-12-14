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
  if [ -n "$KDM_WEB_PASSWORD" ]; then
    # VNC passwords are limited to 8 characters; longer ones are cut off.
    x11vnc -storepasswd "$KDM_WEB_PASSWORD" /tmp/vncpass >/dev/null 2>&1
    set -- -rfbauth /tmp/vncpass
  else
    set -- -nopw
  fi
  x11vnc -display :99 -forever -shared -localhost -rfbport 5900 -quiet "$@" >/tmp/x11vnc.log 2>&1 &
  websockify --web /usr/share/novnc 6080 localhost:5900 >/tmp/novnc.log 2>&1 &
  set --
fi

exec python /app/docker/web/server.py
