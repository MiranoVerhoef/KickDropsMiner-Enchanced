"""A small websocket client (RFC 6455, text messages only) on the standard library.

Enough for Twitch's Hermes websocket: JSON text frames, pings and close.
"""
from __future__ import annotations

import base64
import os
import socket
import ssl
import struct
import urllib.parse


class Closed(Exception):
    """The connection closed or broke."""


class WebSocket:
    def __init__(self, url, origin=None, user_agent=None, timeout=20):
        self.url = url
        self.origin = origin
        self.user_agent = user_agent
        self.timeout = timeout
        self.sock = None
        self._buffer = bytearray()
        self._parts = []

    def connect(self):
        parts = urllib.parse.urlsplit(self.url)
        secure = parts.scheme == "wss"
        port = parts.port or (443 if secure else 80)
        raw = socket.create_connection((parts.hostname, port), timeout=self.timeout)
        sock = ssl.create_default_context().wrap_socket(raw, server_hostname=parts.hostname) if secure else raw
        key = base64.b64encode(os.urandom(16)).decode()
        path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        lines = [f"GET {path} HTTP/1.1", f"Host: {parts.hostname}", "Upgrade: websocket", "Connection: Upgrade",
                 f"Sec-WebSocket-Key: {key}", "Sec-WebSocket-Version: 13"]
        if self.origin:
            lines.append(f"Origin: {self.origin}")
        if self.user_agent:
            lines.append(f"User-Agent: {self.user_agent}")
        sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())
        self.sock = sock
        header = bytearray()
        while b"\r\n\r\n" not in header:
            chunk = sock.recv(4096)
            if not chunk:
                raise Closed("no handshake answer")
            header += chunk
            if len(header) > 65536:
                raise Closed("handshake too long")
        head, _, rest = bytes(header).partition(b"\r\n\r\n")
        status_line = head.split(b"\r\n", 1)[0].decode("latin-1")
        if " 101 " not in status_line + " ":
            self.close()
            raise Closed(f"handshake refused: {status_line}")
        self._buffer = bytearray(rest)

    def _read(self, count):
        while len(self._buffer) < count:
            try:
                chunk = self.sock.recv(65536)
            except socket.timeout:
                raise
            except OSError as exc:
                raise Closed(str(exc)) from exc
            if not chunk:
                raise Closed("connection closed")
            self._buffer += chunk
        data = bytes(self._buffer[:count])
        del self._buffer[:count]
        return data

    def _send_frame(self, opcode, payload):
        header = bytearray([0x80 | opcode])
        length = len(payload)
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header += bytes([0x80 | 126]) + struct.pack("!H", length)
        else:
            header += bytes([0x80 | 127]) + struct.pack("!Q", length)
        mask = os.urandom(4)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        try:
            self.sock.sendall(bytes(header) + mask + masked)
        except OSError as exc:
            raise Closed(str(exc)) from exc

    def send(self, text):
        self._send_frame(0x1, text.encode("utf-8"))

    def recv(self, timeout=None):
        """The next text message, or None when nothing came within timeout seconds."""
        self.sock.settimeout(timeout if timeout is not None else self.timeout)
        while True:
            try:
                first, second = self._read(2)
            except socket.timeout:
                return None
            # once a frame started, wait for all of it
            self.sock.settimeout(self.timeout)
            opcode, final = first & 0x0F, first & 0x80
            length = second & 0x7F
            if length == 126:
                length = struct.unpack("!H", self._read(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._read(8))[0]
            if length > 16 * 1024 * 1024:
                raise Closed("message too big")
            mask = self._read(4) if second & 0x80 else b""
            payload = self._read(length)
            if mask:
                payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
            if opcode == 0x8:
                self.close()
                raise Closed("closed by server")
            if opcode == 0x9:
                self._send_frame(0xA, payload)
                continue
            if opcode == 0xA:
                continue
            if opcode in (0x0, 0x1, 0x2):
                self._parts.append(payload)
                if final:
                    message = b"".join(self._parts)
                    self._parts = []
                    return message.decode("utf-8", "replace")
            self.sock.settimeout(timeout if timeout is not None else self.timeout)

    def close(self):
        sock, self.sock = self.sock, None
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
