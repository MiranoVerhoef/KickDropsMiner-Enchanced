"""Notifications (app, Discord, Pushover) and the Docker viewer."""
from __future__ import annotations

from core.service.common import *  # noqa: F401,F403  (imports and constants shared by the backend)
from core import webpush


class NotificationsMixin:
    """Part of WinUIBackend: notifications (app, Discord, Pushover) and the Docker viewer."""

    def _notify(self, title, message, event=None, platform="kick"):
        """Show a notification in the app and send it to Discord and Pushover, as Settings routes the event.
        platform: kick, twitch, or None for the app itself (updates); each platform can be switched off."""
        if platform and not getattr(self.config, f"notify_{platform}", True):
            return
        if platform:
            title = f"{'Twitch' if platform == 'twitch' else 'Kick'} · {title}"
        if getattr(self.config, "notifications", True) and notify.wants(self.config, event, "app"):
            self.emit({"type": "notify", "title": title, "message": message})
        pwa = notify.wants(self.config, event, "pwa") and bool(webpush.devices())
        if pwa and getattr(self.config, "notify_pwa_first", False):
            # the installed app first; Discord and Pushover only when no device got it
            def push_then_rest():
                if not self._push(title, message):
                    self._notify_rest(title, message, event)
            threading.Thread(target=push_then_rest, daemon=True).start()
            return
        if pwa:
            threading.Thread(target=self._push, args=(title, message), daemon=True).start()
        self._notify_rest(title, message, event)

    def _push(self, title, message, only=None):
        delivered = webpush.send(title, message, only=only)
        if webpush.last_error:
            self._log(f"Push to the installed app failed: {webpush.last_error}", "Notifications", "")
        return delivered

    def _notify_rest(self, title, message, event):
        try:
            notify.queue(self.config, title, message, event=event)
        except Exception as exc:
            debug_print(f"DEBUG: Sending notification failed: {exc}")

    # ---- the installed app (PWA): push to phones and computers -------------------------------

    def push_info(self, _payload=None):
        """What the page needs to sign a device up, and the devices signed up."""
        if not webpush.available():
            return {"ok": True, "available": False, "devices": []}
        try:
            key = webpush.public_key()
        except Exception as exc:
            return {"ok": False, "error": f"Couldn't make the push key: {exc}"}
        return {"ok": True, "available": True, "public_key": key, "devices": webpush.public_devices()}

    def push_subscribe(self, payload):
        try:
            webpush.add((payload or {}).get("subscription"), (payload or {}).get("name"))
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True, "devices": webpush.public_devices()}

    def push_unsubscribe(self, payload):
        webpush.remove(str((payload or {}).get("endpoint") or ""))
        return {"ok": True, "devices": webpush.public_devices()}

    def push_test(self, payload=None):
        endpoint = (payload or {}).get("endpoint") or None
        if self._push("StreamDrop Miner", "Test notification: this device gets them.", only=endpoint):
            return {"ok": True, "message": "Sent"}
        return {"ok": False, "error": f"The push didn't go through: {webpush.last_error or 'no device signed up'}"}

    def _worker_log(self, item_id, message):
        with self._lock:
            idx = self._find_item_index(item_id)
            item = self.config.items[idx] if idx is not None else None
        if item is not None:
            self._log_item(item, message)
        else:
            self._log(message, "Player", "")

    def _place_in_viewer(self, reposition=False):
        """Give every player a spot on the viewer's screen (Docker, setting on) or none."""
        on = self.viewer_layout and bool(getattr(self.config, "show_in_viewer", True))
        workers = list(self.workers.values()) + list(getattr(self, "farm_workers", {}).values())
        for index, worker in enumerate(workers):
            slot = index if on else None
            if getattr(worker, "viewer_index", None) == slot and not reposition:
                continue
            worker.viewer_index = slot
            if getattr(worker, "driver", None) is not None:
                # Chrome is already open: move it now (off the lock, it talks to Chrome).
                threading.Thread(target=worker._position_driver, daemon=True).start()

    def view_session(self, payload=None):
        """Show the players on the container's screen for the viewer (hidden again after 10 minutes)."""
        show = bool((payload or {}).get("show", True))
        with self._lock:
            workers = list(self.workers.values()) + list(getattr(self, "farm_workers", {}).values())
            timer = getattr(self, "_view_session_timer", None)
            if timer is not None:
                timer.cancel()
                self._view_session_timer = None
        shown = sum(1 for index, worker in enumerate(workers) if worker.show_on_screen(show, index))
        if show and shown:
            timer = threading.Timer(self.VIEW_SESSION_SECONDS, lambda: self.view_session({"show": False}))
            timer.daemon = True
            self._view_session_timer = timer
            timer.start()
        if show and not shown:
            return {"ok": True, "players": 0, "message": "Nothing is playing right now; the viewer shows an empty screen."}
        return {"ok": True, "players": shown}

    def test_notification(self, _payload=None):
        """Send a test message to Discord and Pushover and say how each went."""
        results = notify.send_all(self.config, "StreamDrop Miner", "Test notification: this channel works.", wait=True)
        if not results:
            return {"ok": False, "error": "Set a Discord webhook or Pushover keys first."}
        failed = {name: error for name, error in results.items() if error}
        if failed:
            return {"ok": False, "error": "; ".join(f"{name}: {error}" for name, error in failed.items()),
                    "results": results}
        return {"ok": True, "message": "Sent to " + " and ".join(results), "results": results}
