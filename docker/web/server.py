"""Web server for the Docker version of Kick Drop Miner.

Wraps the same backend the Windows app uses (core.winui_service.WinUIBackend):
  POST /api/command/<name>   run a backend command with a JSON payload
  GET  /api/events           server-sent events: state, log, notify, rewards, drops
  GET  /                     the web interface (docker/web/static)

Standard library only. Set KDM_WEB_PASSWORD to require a password (HTTP Basic,
any user name). Set KDM_NOTIFY_URL to forward notifications to ntfy or a
Discord webhook.
"""
from __future__ import annotations

import base64
import hmac
import json
import mimetypes
import os
import queue
import signal
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

APP_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
if APP_DIR not in sys.path:
    sys.path.insert(0, APP_DIR)

from core.winui_service import WinUIBackend  # noqa: E402

HOST = os.environ.get("KDM_WEB_HOST", "0.0.0.0")
PORT = int(os.environ.get("KDM_WEB_PORT", "8080"))
USERNAME = os.environ.get("KDM_WEB_USER", "").strip() or "admin"
PASSWORD = os.environ.get("KDM_WEB_PASSWORD", "")
NOTIFY_URL = os.environ.get("KDM_NOTIFY_URL", "")
VNC_URL = os.environ.get("KDM_VNC_URL", "")  # empty: same host, port KDM_VNC_PORT
# The host port mapped to the viewer (6080 inside the container), for the link.
VNC_PORT = "".join(ch for ch in os.environ.get("KDM_VNC_PORT", "") if ch.isdigit()) or "6080"
VNC_ENABLED = os.environ.get("KDM_VNC", "1") == "1"

# Commands the web interface may run. "shutdown" stays with the container.
ALLOWED_COMMANDS = {
    "state", "cached_drops", "add_manual", "edit_manual", "fetch_drops", "add_campaign",
    "add_campaigns", "check_accounts", "remove", "delete_finished", "start_queue", "stop_queue", "skip_creator",
    "remove_account", "rename_account", "start_login", "finish_login", "cancel_login",
    "login_password", "login_code",
    "update_settings", "sync_progress", "reward_history",
}
# Lowest stream resolution (160p) unless KDM_LOW_BANDWIDTH=0.
LOW_BANDWIDTH = os.environ.get("KDM_LOW_BANDWIDTH", "1") != "0"
# The player window always sits off the virtual screen, so the sign-in viewer
# shows only the login browser; resolution is fixed while LOW_BANDWIDTH is on.
# Settings that point the backend at files on disk are not changeable from the web either.
BLOCKED_SETTINGS = {"chromedriver_path", "extension_path", "hide_player", "mini_player"} | (
    {"stream_quality", "force_160p"} if LOW_BANDWIDTH else set())


def apply_container_settings(backend):
    """Settings the container always uses, whatever config.json says."""
    config = backend.config
    config.hide_player = True
    config.mini_player = False
    if LOW_BANDWIDTH:
        config.stream_quality = "160"
        config.force_160p = True
    config.save()
STATE_EVENT_INTERVAL = 1.0  # seconds between state pushes per client


class EventHub:
    """Fans backend events out to every open /api/events stream.

    State and progress events arrive up to several times a second; only the
    newest one is kept and pushed once per STATE_EVENT_INTERVAL.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._clients: list[queue.Queue] = []
        self._pending_state = None
        threading.Thread(target=self._state_pump, daemon=True).start()

    def subscribe(self):
        client = queue.Queue(maxsize=500)
        with self._lock:
            self._clients.append(client)
        return client

    def unsubscribe(self, client):
        with self._lock:
            if client in self._clients:
                self._clients.remove(client)

    def publish(self, event):
        if not isinstance(event, dict):
            return
        if event.get("type") in ("state", "progress"):
            with self._lock:
                self._pending_state = event.get("state")
            return
        if event.get("type") == "notify":
            forward_notification(event.get("title", ""), event.get("message", ""))
        self._broadcast(event)

    def _broadcast(self, event):
        with self._lock:
            clients = list(self._clients)
        for client in clients:
            try:
                client.put_nowait(event)
            except queue.Full:
                pass  # a stalled browser tab misses events; it reloads state on reconnect

    def _state_pump(self):
        while True:
            time.sleep(STATE_EVENT_INTERVAL)
            with self._lock:
                state, self._pending_state = self._pending_state, None
            if state is not None:
                self._broadcast({"type": "state", "state": state})


def forward_notification(title, message):
    if not NOTIFY_URL:
        return

    def send():
        try:
            if "discord.com/api/webhooks" in NOTIFY_URL or "discordapp.com/api/webhooks" in NOTIFY_URL:
                body = json.dumps({"content": f"**{title}**\n{message}"}).encode("utf-8")
                headers = {"Content-Type": "application/json"}
            else:  # ntfy and other plain-text webhooks
                body = message.encode("utf-8")
                headers = {"Title": title.encode("ascii", "replace").decode("ascii"), "Content-Type": "text/plain; charset=utf-8"}
            request = urllib.request.Request(NOTIFY_URL, data=body, headers=headers, method="POST")
            urllib.request.urlopen(request, timeout=10).close()
        except Exception as exc:
            print(f"Notification webhook failed: {exc}", file=sys.stderr)

    threading.Thread(target=send, daemon=True).start()


HUB = EventHub()
BACKEND = None  # created in main() so the server is listening before Chrome starts


class Handler(BaseHTTPRequestHandler):
    server_version = "KickDropsMiner"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # keep the container log for the miner itself
        pass

    # ---- helpers ---------------------------------------------------------

    def _authorized(self):
        if not PASSWORD:
            return True
        header = self.headers.get("Authorization", "")
        if not header.startswith("Basic "):
            return False
        try:
            user, _, given = base64.b64decode(header[6:]).decode("utf-8").partition(":")
        except Exception:
            return False
        user_ok = hmac.compare_digest(user.encode("utf-8"), USERNAME.encode("utf-8"))
        password_ok = hmac.compare_digest(given.encode("utf-8"), PASSWORD.encode("utf-8"))
        return user_ok and password_ok

    def _deny(self):
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="Kick Drop Miner", charset="UTF-8"')
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _send_json(self, status, data):
        body = json.dumps(data, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    # ---- routes ------------------------------------------------------------

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/healthz":  # for Docker's health check; reveals nothing
            return self._send_json(200, {"ok": BACKEND is not None})
        if not self._authorized():
            return self._deny()
        if path == "/api/events":
            return self._events()
        if path == "/api/info":
            return self._send_json(200, {"vnc": VNC_ENABLED, "vnc_url": VNC_URL, "vnc_port": VNC_PORT, "password": bool(PASSWORD),
                                          "low_bandwidth": LOW_BANDWIDTH,
                                          "version": os.environ.get("KDM_VERSION", "dev")})
        return self._static(path)

    def do_POST(self):
        if not self._authorized():
            return self._deny()
        path = urlparse(self.path).path
        if not path.startswith("/api/command/"):
            return self._send_json(404, {"ok": False, "error": "Not found"})
        command = path[len("/api/command/"):]
        if command not in ALLOWED_COMMANDS:
            return self._send_json(400, {"ok": False, "error": f"Unknown command: {command}"})
        if BACKEND is None:
            return self._send_json(503, {"ok": False, "error": "Starting up"})
        try:
            length = int(self.headers.get("Content-Length") or 0)
            payload = json.loads(self.rfile.read(length) or b"{}") if length else {}
            if not isinstance(payload, dict):
                payload = {}
        except Exception:
            return self._send_json(400, {"ok": False, "error": "Invalid JSON"})
        if command == "update_settings":
            payload = {key: value for key, value in payload.items() if key not in BLOCKED_SETTINGS}
        try:
            result = BACKEND.handle(command, payload)
        except Exception as exc:
            result = {"ok": False, "error": str(exc)}
        self._send_json(200, result if isinstance(result, dict) else {"ok": True, "result": result})

    def _events(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        client = HUB.subscribe()
        try:
            if BACKEND is not None:
                self._write_event({"type": "state", "state": BACKEND.state()})
            while True:
                try:
                    event = client.get(timeout=15)
                except queue.Empty:
                    self.wfile.write(b": keep-alive\n\n")
                    self.wfile.flush()
                    continue
                self._write_event(event)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass
        finally:
            HUB.unsubscribe(client)
            self.close_connection = True

    def _write_event(self, event):
        data = json.dumps(event, separators=(",", ":"))
        self.wfile.write(f"data: {data}\n\n".encode("utf-8"))
        self.wfile.flush()

    def _static(self, path):
        if path in ("", "/"):
            path = "/index.html"
        full = os.path.abspath(os.path.join(STATIC_DIR, path.lstrip("/")))
        if not full.startswith(STATIC_DIR + os.sep) or not os.path.isfile(full):
            return self._send_json(404, {"ok": False, "error": "Not found"})
        with open(full, "rb") as file:
            body = file.read()
        self.send_response(200)
        self.send_header("Content-Type", (mimetypes.guess_type(full)[0] or "application/octet-stream") + ("; charset=utf-8" if full.endswith((".html", ".js", ".css")) else ""))
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def main():
    global BACKEND
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    server.daemon_threads = True
    if not PASSWORD:
        print("WARNING: KDM_WEB_PASSWORD is not set; anyone who can reach port "
              f"{PORT} can control the miner and its Kick accounts.", file=sys.stderr)
    print(f"Kick Drop Miner web interface on http://{HOST}:{PORT}", flush=True)

    stopping = threading.Event()

    def stop(*_args):
        if stopping.is_set():
            return
        stopping.set()
        print("Stopping: saving progress and closing Chrome", flush=True)
        try:
            if BACKEND is not None:
                BACKEND.shutdown()
        finally:
            threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    BACKEND = WinUIBackend(HUB.publish)
    apply_container_settings(BACKEND)
    try:
        server.serve_forever(poll_interval=0.5)
    finally:
        stop()


if __name__ == "__main__":
    main()
