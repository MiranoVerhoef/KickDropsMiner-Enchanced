"""The Docker web server passes the browser viewer through at /vnc/ on its own port."""
import base64
import importlib.util
import os
import socket
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_server():
    spec = importlib.util.spec_from_file_location("kdm_web_server", os.path.join(ROOT, "docker", "web", "server.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeWebsockify:
    """Answers the upgrade like websockify, then echoes what it gets."""

    def __init__(self):
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen()
        self.request = b""
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        conn, _ = self.sock.accept()
        while b"\r\n\r\n" not in self.request:
            self.request += conn.recv(4096)
        conn.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n\r\n")
        while True:
            data = conn.recv(4096)
            if not data:
                break
            conn.sendall(data)
        conn.close()


class WebViewerTests(unittest.TestCase):
    def setUp(self):
        self.server_module = load_server()
        self.server_module.PASSWORD = "secret"
        self.novnc = tempfile.mkdtemp()
        with open(os.path.join(self.novnc, "vnc.html"), "w") as file:
            file.write("noVNC page")
        self.upstream = FakeWebsockify()
        patches = [
            mock.patch.object(self.server_module, "NOVNC_DIR", self.novnc),
            mock.patch.object(self.server_module, "VNC_INTERNAL", self.upstream.sock.getsockname()),
            mock.patch.object(self.server_module, "VNC_ENABLED", True),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), self.server_module.Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.shutdown)
        self.port = self.httpd.server_address[1]

    def get(self, path, auth=True):
        request = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}")
        if auth:
            request.add_header("Authorization", "Basic " + base64.b64encode(b"admin:secret").decode())
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as exc:
            return exc.code, b""

    def upgrade(self, path, auth=False):
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        lines = [f"GET {path} HTTP/1.1", "Host: x", "Upgrade: websocket", "Connection: Upgrade",
                 "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==", "Sec-WebSocket-Version: 13"]
        if auth:
            lines.append("Authorization: Basic " + base64.b64encode(b"admin:secret").decode())
        sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())
        return sock

    def test_viewer_page_is_behind_the_password(self):
        self.assertEqual(self.get("/vnc/vnc.html", auth=False)[0], 401)
        self.assertEqual(self.get("/vnc/vnc.html"), (200, b"noVNC page"))
        self.assertEqual(self.get("/vnc/../server.py")[0], 404)

    def test_the_latest_log_lines_are_kept_for_pages_that_connect_later(self):
        hub = self.server_module.HUB
        for n in range(self.server_module.LOG_HISTORY + 5):
            hub.publish({"type": "log", "log": {"time": "12:00:00", "message": f"line {n}"}})
        history = hub.log_history()
        self.assertEqual(self.server_module.LOG_HISTORY, len(history))
        self.assertEqual(f"line {self.server_module.LOG_HISTORY + 4}", history[-1]["message"])
        self.assertEqual("line 5", history[0]["message"])

    def test_only_the_install_files_skip_the_password(self):
        status, body = self.get("/manifest.webmanifest", auth=False)
        self.assertEqual(200, status)
        self.assertIn(b"StreamDrop Miner", body)
        self.assertEqual(self.get("/icon-192.png", auth=False)[0], 200)
        self.assertEqual(self.get("/index.html", auth=False)[0], 401)
        self.assertEqual(self.get("/app.js", auth=False)[0], 401)
        self.assertEqual(self.get("/api/info", auth=False)[0], 401)

    def test_socket_needs_the_key_or_the_password(self):
        sock = self.upgrade("/vnc/websockify?token=wrong")
        self.assertIn(b" 401 ", sock.recv(4096))
        sock.close()

    def test_socket_is_passed_through(self):
        sock = self.upgrade(f"/vnc/websockify?token={self.server_module.VNC_TOKEN}")
        self.assertIn(b" 101 ", sock.recv(4096))
        sock.sendall(b"frame")
        self.assertEqual(sock.recv(4096), b"frame")
        sock.close()
        self.assertTrue(self.upstream.request.startswith(b"GET /websockify HTTP/1.1"))
        self.assertNotIn(b"Authorization", self.upstream.request)


if __name__ == "__main__":
    unittest.main()
