"""Light mode: be a viewer of a Kick stream without Chrome or video.

Kick's own player gets a viewer token, opens Kick's viewer connection, tells it which channel
it shows, keeps the connection alive and reports each watched minute. This does the same with
the account's saved login, which is what makes Kick count the time for drops. It costs a few
KB a minute instead of a video stream.

Kick counts one stream per account: the newest viewer wins, so an account must never have a
light viewer and a Chrome player (or its owner's browser) on Kick at the same time.

Needs curl_cffi, which connects the way Chrome does (Kick's Cloudflare refuses plain Python).
"""
try:
    from curl_cffi import requests as _browserlike
except ImportError:  # light mode unavailable; the app uses the Chrome player
    _browserlike = None

from .api import _account_session

TOKEN_URL = "https://websockets.kick.com/viewer/v1/token"
CONNECT_URL = "wss://websockets.kick.com/viewer/v1/connect?token={}"
# Identifies Kick's web player to the viewer service (public; sent by kick.com itself).
CLIENT_TOKEN = "e1393935a959b4020a4491574f6490129f678acdaa92760471263db43487f823"


def available():
    return _browserlike is not None


class ViewerError(Exception):
    """The viewer connection could not be opened or broke."""


class KickViewer:
    """One account's viewer connection to one channel."""

    def __init__(self, account_id, channel_id):
        if not available():
            raise ViewerError("light mode needs the curl_cffi package")
        self.account_id = account_id
        self.channel_id = channel_id
        self._session = None
        self._socket = None
        self._said_handshake = False

    @property
    def connected(self):
        return self._socket is not None and not getattr(self._socket, "closed", False)

    def open(self):
        token, cookie_header = _account_session(self.account_id)
        if not token:
            raise ViewerError("this account has no saved Kick login")
        self._session = _browserlike.Session(impersonate="chrome")
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json",
                   "Origin": "https://kick.com", "Referer": "https://kick.com/"}
        if cookie_header:
            headers["Cookie"] = cookie_header
        self._session.headers.update(headers)
        try:
            answer = self._session.get(TOKEN_URL, headers={"X-Client-Token": CLIENT_TOKEN}, timeout=15)
        except Exception as error:
            raise ViewerError(f"no answer from Kick's viewer service: {error}") from error
        viewer_token = None
        if answer.status_code == 200:
            try:
                viewer_token = ((answer.json() or {}).get("data") or {}).get("token")
            except ValueError:
                viewer_token = None
        if not viewer_token:
            raise ViewerError(f"Kick's viewer service answered {answer.status_code}")
        try:
            self._socket = self._session.ws_connect(CONNECT_URL.format(viewer_token), timeout=15)
        except Exception as error:
            raise ViewerError(f"could not open Kick's viewer connection: {error}") from error
        self._said_handshake = False
        self.keep_alive()

    def keep_alive(self):
        """Every ~15 s, as Kick's player does: the channel handshake and a ping, taking turns."""
        if self._said_handshake:
            message = {"type": "ping"}
        else:
            message = {"type": "channel_handshake", "data": {"message": {"channelId": self.channel_id}}}
        self._said_handshake = not self._said_handshake
        self._send(message)
        self._drain()

    def watched_a_minute(self, livestream_id):
        """The once-a-minute report that makes Kick count the minute."""
        self._send({"type": "user_event", "data": {"message": {
            "name": "tracking.user.watch.livestream",
            "channel_id": self.channel_id,
            "livestream_id": livestream_id,
        }}})

    def _send(self, message):
        if not self.connected:
            raise ViewerError("the viewer connection is closed")
        try:
            self._socket.send_json(message)
        except Exception as error:
            raise ViewerError(f"the viewer connection broke: {error}") from error

    def _drain(self):
        """Read Kick's answers (pongs) so they do not pile up; nothing in them is needed."""
        try:
            self._socket.recv(timeout=0.5)
        except Exception:
            pass

    def close(self):
        socket, self._socket = self._socket, None
        for thing in (socket, self._session):
            try:
                if thing is not None:
                    thing.close()
            except Exception:
                pass
        self._session = None
