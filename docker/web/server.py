"""Web server for the Docker version of StreamDrop Miner.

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
import collections
import hmac
import json
import mimetypes
import os
import queue
import secrets
import select
import socket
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
VNC_URL = os.environ.get("KDM_VNC_URL", "")  # empty: the viewer at /vnc/ on this page's own address and port
# The viewer (noVNC + websockify on 6080) only listens inside the container; this
# server passes it through at /vnc/, behind the page's password, on whatever port is mapped.
NOVNC_DIR = os.environ.get("KDM_NOVNC_DIR", "/opt/novnc")
VNC_INTERNAL = ("127.0.0.1", 6080)
# Some browsers do not send the page's password with a WebSocket; the viewer link
# carries this random key instead (new on every start).
VNC_TOKEN = secrets.token_urlsafe(24)
VNC_ENABLED = os.environ.get("KDM_VNC", "1") == "1"

MAX_BODY = 300 * 1024 * 1024  # a zip of the old Twitch miner's folder, base64 in JSON

# Commands the web interface may run. "shutdown" stays with the container.
ALLOWED_COMMANDS = {
    "state", "cached_drops", "add_manual", "edit_manual", "fetch_drops", "add_campaign",
    "add_campaigns", "check_accounts", "move_item", "test_notification", "view_session", "remove", "delete_finished", "start_queue", "stop_queue", "skip_creator",
    "remove_account", "rename_account", "start_login", "finish_login", "cancel_login",
    "login_password", "login_code",
    "update_settings", "sync_progress", "reward_history", "drop_history",
    "points_overview", "points_channel", "points_predictions", "subscriptions", "twitch_import",
    "twitch_login_start", "twitch_login_cancel", "twitch_remove_account", "twitch_rename_account", "remove_twitch_link", "twitch_drops",
    "twitch_rewards", "twitch_reward_alert", "push_info", "push_subscribe", "push_unsubscribe", "push_test",
    "export_data", "import_data", "add_auto_games_now",
}
# Lowest stream resolution (160p) unless KDM_LOW_BANDWIDTH=0.
LOW_BANDWIDTH = os.environ.get("KDM_LOW_BANDWIDTH", "1") != "0"
# The player window always sits off the virtual screen, so the sign-in viewer
# shows only the login browser; resolution is fixed while LOW_BANDWIDTH is on.
# Settings that point the backend at files on disk are not changeable from the web either.
BLOCKED_SETTINGS = {"chromedriver_path", "extension_path", "hide_player", "mini_player"} | (
    {"stream_quality", "force_160p"} if LOW_BANDWIDTH else set())


mimetypes.add_type("application/manifest+json", ".webmanifest")
# Phones and desktop shortcuts fetch these without the password when installing the page.
PUBLIC_FILES = {"/manifest.webmanifest", "/favicon.ico", "/apple-touch-icon.png", "/icon-maskable.png",
                *(f"/icon-{size}.png" for size in (32, 48, 96, 192, 256, 512))}


def apply_container_settings(backend):
    """Settings the container always uses, whatever config.json says."""
    config = backend.config
    config.hide_player = True
    # Players sit on the viewer's screen unless "Show players in the viewer" is off.
    backend.viewer_layout = True
    config.mini_player = False
    if LOW_BANDWIDTH:
        config.stream_quality = "160"
        config.force_160p = True
    config.save()
STATE_EVENT_INTERVAL = 1.0  # seconds between state pushes per client


LOG_HISTORY = 500


class EventHub:
    """Fans backend events out to every open /api/events stream.

    State and progress events arrive up to several times a second; only the
    newest one is kept and pushed once per STATE_EVENT_INTERVAL.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._clients: list[queue.Queue] = []
        self._pending_state = None
        # The latest log lines, sent to every page that connects: a phone reopens the page often.
        self._logs = collections.deque(maxlen=LOG_HISTORY)
        threading.Thread(target=self._state_pump, daemon=True).start()

    def log_history(self):
        with self._lock:
            return list(self._logs)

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
        if event.get("type") == "log" and isinstance(event.get("log"), dict):
            # Also in `docker logs`, so problems can be read without opening the page.
            entry = event["log"]
            where = " · ".join(part for part in (entry.get("drop"), entry.get("creator")) if part)
            print(f"[{entry.get('time', '')}] {entry.get('message', '')}" + (f" ({where})" if where else ""), flush=True)
            with self._lock:
                self._logs.append(entry)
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


NOTES_DIR = os.path.join(APP_DIR, "docs", "release-notes")


def release_notes(limit=8):
    """The newest release notes, newest first: [{"version": "2.6.0", "text": markdown}]."""
    notes = []
    try:
        names = os.listdir(NOTES_DIR)
    except OSError:
        return []
    for name in names:
        if not (name.startswith("v") and name.endswith(".md")):
            continue
        version = name[1:-3]
        try:
            key = tuple(int(part) for part in version.split("."))
        except ValueError:
            continue
        with open(os.path.join(NOTES_DIR, name), encoding="utf-8") as file:
            notes.append((key, {"version": version, "text": file.read()}))
    notes.sort(key=lambda entry: entry[0], reverse=True)
    return test_build_notes() + [note for _, note in notes[:limit]]


def test_build_notes(running=None):
    """For a test build (3.0.0-beta.N): the changes per beta, up to this one, newest first."""
    running = running if running is not None else os.environ.get("KDM_VERSION", "")
    if "-beta." not in running:
        return []
    base = running.split("-beta.")[0]
    try:
        with open(os.path.join(NOTES_DIR, f"v{base}-beta.md"), encoding="utf-8") as file:
            text = file.read()
    except OSError:
        return []
    out = []
    for block in text.split("\n## ")[1:]:
        title, _, body = block.partition("\n")
        version = title.strip()
        try:
            newer = int(version.split("-beta.")[1]) > int(running.split("-beta.")[1])
        except (IndexError, ValueError):
            continue
        if not newer:
            out.append({"version": version, "text": body.strip()})
    return out


class UpdateCheck:
    """The newest release on GitHub, checked every 6 hours; notifies once per new version."""

    URL = "https://api.github.com/repos/BlameTheDNS/StreamDropMiner/releases/latest"
    INTERVAL = 6 * 60 * 60

    def __init__(self):
        self.latest = None  # {"version": "2.7.0", "url": "..."} when newer than this image

    @staticmethod
    def _key(version):
        try:
            return tuple(int(part) for part in str(version).lstrip("v").split("-")[0].split("."))
        except ValueError:
            return None

    def check(self):
        current = self._key(os.environ.get("KDM_VERSION", ""))
        if current is None:
            return  # dev or test build (pr-N, edge): nothing to compare with
        request = urllib.request.Request(self.URL, headers={"Accept": "application/vnd.github+json",
                                                            "User-Agent": "kick-drop-miner-docker"})
        with urllib.request.urlopen(request, timeout=15) as response:
            release = json.load(response)
        newest = self._key(release.get("tag_name", ""))
        if newest and newest > current:
            version = release["tag_name"].lstrip("v")
            first_time = not self.latest or self.latest.get("version") != version
            self.latest = {"version": version, "url": release.get("html_url", "")}
            if first_time and BACKEND is not None:
                BACKEND._notify("New version available",
                                f"StreamDrop Miner {version} is out. Pull the :latest image to update.",
                                event="update_available")

    def loop(self):
        time.sleep(60)
        while True:
            try:
                self.check()
            except Exception as exc:
                print(f"Update check failed: {exc}", flush=True)
            time.sleep(self.INTERVAL)


UPDATES = UpdateCheck()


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
    server_version = "StreamDropMiner"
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
        self.send_header("WWW-Authenticate", 'Basic realm="StreamDrop Miner", charset="UTF-8"')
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
        if path in PUBLIC_FILES:  # phones fetch these without the password when installing the page
            return self._static(path)
        if path == "/vnc/websockify":
            token = dict(part.partition("=")[::2] for part in (urlparse(self.path).query or "").split("&")).get("token", "")
            if not (self._authorized() or hmac.compare_digest(token.encode(), VNC_TOKEN.encode())):
                return self._deny()
            return self._vnc_socket()
        if not self._authorized():
            return self._deny()
        if path.startswith("/vnc/"):
            if not VNC_ENABLED:
                return self._send_json(404, {"ok": False, "error": "The browser viewer is off (KDM_VNC=0)"})
            return self._static(path[len("/vnc"):], NOVNC_DIR)
        if path == "/api/events":
            return self._events()
        if path == "/api/release-notes":
            return self._send_json(200, {"notes": release_notes()})
        if path == "/api/info":
            return self._send_json(200, {"vnc": VNC_ENABLED, "vnc_url": VNC_URL, "vnc_token": VNC_TOKEN, "password": bool(PASSWORD),
                                          "low_bandwidth": LOW_BANDWIDTH,
                                          "version": os.environ.get("KDM_VERSION", "dev"),
                                          "latest": UPDATES.latest})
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
            if length > MAX_BODY:
                return self._send_json(413, {"ok": False, "error": "Upload too big (max 300 MB)."})
            payload = json.loads(self.rfile.read(length) or b"{}") if length else {}
            if not isinstance(payload, dict):
                payload = {}
        except Exception:
            return self._send_json(400, {"ok": False, "error": "Invalid JSON"})
        if command == "twitch_import":
            payload.pop("path", None)  # the web page uploads the zip; it never names files in the container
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
            self._write_event({"type": "log_history", "logs": HUB.log_history()})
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

    def _vnc_socket(self):
        """Pass the viewer's WebSocket through to websockify inside the container."""
        if not VNC_ENABLED or self.headers.get("Upgrade", "").lower() != "websocket":
            return self._send_json(400, {"ok": False, "error": "Not a viewer connection"})
        try:
            upstream = socket.create_connection(VNC_INTERNAL, timeout=5)
        except OSError:
            return self._send_json(502, {"ok": False, "error": "The browser viewer is not running"})
        self.close_connection = True
        try:
            head = ["GET /websockify HTTP/1.1"] + [f"{key}: {value}" for key, value in self.headers.items()
                                                  if key.lower() not in ("authorization", "cookie")]
            upstream.sendall(("\r\n".join(head) + "\r\n\r\n").encode("latin-1"))
            client = self.connection
            client.settimeout(None)
            upstream.settimeout(None)
            while True:
                readable, _, _ = select.select([client, upstream], [], [], 60)
                for source in readable:
                    data = source.recv(65536)
                    if not data:
                        return
                    (upstream if source is client else client).sendall(data)
        except OSError:
            pass
        finally:
            upstream.close()

    def _static(self, path, root=None):
        root = root or STATIC_DIR
        if path in ("", "/"):
            path = "/index.html"
        full = os.path.abspath(os.path.join(root, path.lstrip("/")))
        if not full.startswith(os.path.abspath(root) + os.sep) or not os.path.isfile(full):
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
    print(f"StreamDrop Miner web interface on http://{HOST}:{PORT}", flush=True)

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
    if os.environ.get("KDM_UPDATE_CHECK", "1") != "0":
        threading.Thread(target=UPDATES.loop, daemon=True).start()
    try:
        server.serve_forever(poll_interval=0.5)
    finally:
        stop()


if __name__ == "__main__":
    main()
