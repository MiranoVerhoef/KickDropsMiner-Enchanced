"""The light player: watches a Kick stream through Kick's viewer connection, without Chrome."""
import random
import time

from . import api as kick_api
from .kick_viewer import KickViewer, ViewerError
from .worker import StreamWorker

RECONNECTS_BEFORE_GIVING_UP = 3


class LightStreamWorker(StreamWorker):
    """Same outcome and switching rules as the Chrome player; no browser, no video.

    Set `switch_to_chrome` and call stop() to have the backend start the drop again with the
    Chrome player (used when Kick stops counting the light player's time).
    """

    light = True

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.switch_to_chrome = False
        self._viewer = None
        self._channel_id = None
        self._livestream_id = None
        self._next_keep_alive = 0.0
        self._next_minute = 0.0
        self._failed_reconnects = 0

    # Nothing to place or show: there is no window.
    def _position_driver(self):
        pass

    def show_on_screen(self, show, index=0):
        return False

    def apply_stream_quality(self, force=False):
        pass

    def ensure_player_state(self):
        """'Playing' means: the viewer connection is open."""
        return True if self._viewer is not None and self._viewer.connected else None

    def _read_channel(self):
        channel = kick_api.kick_channel_info(self.url)
        if not channel or not channel.get("id"):
            return False
        self._channel_id = channel["id"]
        stream = channel.get("livestream") or {}
        self._livestream_id = stream.get("id") if stream.get("is_live") else None
        return True

    def _connect(self):
        if self._viewer is not None:
            self._viewer.close()
        self._viewer = KickViewer(self.account_id, self._channel_id)
        self._viewer.open()
        now = time.monotonic()
        self._next_keep_alive = now + 12 + random.uniform(0, 5)
        self._next_minute = now + 60

    def _open_stream(self):
        self._log("Watching without Chrome (light mode)")
        if not self._read_channel():
            raise ViewerError("Kick did not return this channel")
        self._connect()
        self._log(f"Connected to Kick as a viewer of {self.url.rstrip('/').rsplit('/', 1)[-1]}")

    def _between_checks(self):
        """Keep the viewer connection alive and report each watched minute; reconnect when it breaks."""
        now = time.monotonic()
        try:
            if self._viewer is None or not self._viewer.connected:
                raise ViewerError("the viewer connection closed")
            if now >= self._next_keep_alive:
                self._viewer.keep_alive()
                self._next_keep_alive = now + 12 + random.uniform(0, 5)
            if now >= self._next_minute:
                self._next_minute = now + 60
                if self._last_live_value and self._read_channel() and self._livestream_id:
                    self._viewer.watched_a_minute(self._livestream_id)
            self._failed_reconnects = 0
        except ViewerError as problem:
            if self.stop_event.is_set():
                return
            self._failed_reconnects += 1
            if self._failed_reconnects > RECONNECTS_BEFORE_GIVING_UP:
                raise ViewerError(f"{problem} (gave up after {RECONNECTS_BEFORE_GIVING_UP} reconnects)") from problem
            self._log(f"Viewer connection lost ({problem}); reconnecting")
            self.stop_event.wait(5 * self._failed_reconnects)
            try:
                self._connect()
            except ViewerError as again:
                self._log(f"Reconnect failed: {again}")

    def _close_chrome(self):
        viewer, self._viewer = self._viewer, None
        if viewer is not None:
            viewer.close()
        super()._close_chrome()
