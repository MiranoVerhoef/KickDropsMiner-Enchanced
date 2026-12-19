"""Send the miner's notifications to Discord (webhook) and Pushover.

Both are optional and set in Settings. Messages carry only what the app shows
itself (claimed rewards, login needed, queue finished), never a login.
"""
import json
import threading
import time
import urllib.parse
import urllib.request

PUSHOVER_URL = "https://api.pushover.net/1/messages.json"


def _post(url, body, content_type, timeout=10):
    request = urllib.request.Request(url, data=body, headers={"Content-Type": content_type,
                                                              "User-Agent": "StreamDropMiner"}, method="POST")
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.status


def is_discord_webhook(url):
    parsed = urllib.parse.urlparse((url or "").strip())
    return parsed.scheme == "https" and parsed.hostname in ("discord.com", "discordapp.com", "ptb.discord.com",
                                                             "canary.discord.com") and parsed.path.startswith("/api/webhooks/")


def send_discord(webhook, title, message):
    body = json.dumps({"username": "StreamDrop Miner", "content": f"**{title}**\n{message}"[:1900]}).encode("utf-8")
    return _post(webhook.strip(), body, "application/json")


def send_pushover(user_key, app_token, title, message):
    body = urllib.parse.urlencode({"token": app_token.strip(), "user": user_key.strip(),
                                   "title": title[:250], "message": message[:1000] or title}).encode("utf-8")
    return _post(PUSHOVER_URL, body, "application/x-www-form-urlencoded")


def masked(value):
    """First three characters and ***, so a saved key is recognisable but not readable."""
    value = str(value or "").strip()
    if not value:
        return ""
    if is_discord_webhook(value):
        # The start of the URL is the same for every webhook: show the webhook's id.
        value = value.split("/api/webhooks/", 1)[1]
    return value[:3] + "***"


# Events the app notifies about, in the order the Settings table shows them.
EVENTS = {
    "watch_started": "Started watching a streamer",
    "drop_claimed": "Drop claimed",
    "case_claimed": "Kick reward case claimed",
    "login_needed": "Login needed",
    "queue_finished": "Kick queue finished",
    "player_problem": "Kick player can't start or isn't counting",
    "wont_finish": "Kick drop can't finish in time",
    "auto_added": "Kick drops added automatically",
    "update_available": "New version available",
    "gift_sub": "Twitch gift sub received",
    "points_goal": "Twitch points enough for a reward",
}
CHANNELS = ("app", "pwa", "discord", "pushover")  # pwa: push to the page installed as an app (Docker)


def routes(config):
    """{event: {channel: on}}: every event goes everywhere unless switched off in Settings."""
    saved = getattr(config, "notify_events", None)
    saved = saved if isinstance(saved, dict) else {}
    table = {}
    for event in EVENTS:
        row = saved.get(event) if isinstance(saved.get(event), dict) else {}
        table[event] = {channel: bool(row.get(channel, True)) for channel in CHANNELS}
    return table


def wants(config, event, channel):
    if not event:
        return True
    return routes(config).get(event, {}).get(channel, True)


def channels(config):
    """The configured channels as (name, send function) pairs."""
    found = []
    webhook = getattr(config, "discord_webhook", "") or ""
    if is_discord_webhook(webhook):
        found.append(("Discord", lambda title, message: send_discord(webhook, title, message)))
    user, token = getattr(config, "pushover_user", "") or "", getattr(config, "pushover_token", "") or ""
    if user.strip() and token.strip():
        found.append(("Pushover", lambda title, message: send_pushover(user, token, title, message)))
    return found


# Messages to Discord and Pushover wait this long so several become one (fewer pushes, less of the
# Pushover monthly limit). The in-app pop-up is never held back.
_pending = {}  # channel name: (send, [(title, message)])
_pending_lock = threading.Lock()


def combined(messages):
    """One (title, message) for a list of them."""
    if len(messages) == 1:
        return messages[0]
    return f"StreamDrop Miner: {len(messages)} updates", "\n".join(f"• {t}: {m}" for t, m in messages)


def _flush(name):
    with _pending_lock:
        send, messages = _pending.pop(name, (None, []))
    if send and messages:
        try:
            send(*combined(messages))
        except Exception:
            pass  # a failed notification never stops the miner


def queue(config, title, message, event=None, delay=None):
    """Send to every configured channel this event is on for, combined with others sent within delay seconds."""
    delay = int(getattr(config, "notify_batch_seconds", 60) if delay is None else delay)
    if delay <= 0:
        return send_all(config, title, message, event=event)
    for name, send in channels(config):
        if not wants(config, event, name.lower()):
            continue
        with _pending_lock:
            first = name not in _pending
            _pending.setdefault(name, (send, []))[1].append((title, message))
        if first:
            timer = threading.Timer(delay, _flush, args=(name,))
            timer.daemon = True
            timer.start()
    return {}


def send_all(config, title, message, wait=False, event=None):
    """Send to every configured channel (that this event is switched on for).

    With wait, returns {channel: error or ""}."""
    results = {}

    def run(name, send):
        try:
            send(title, message)
            results[name] = ""
        except Exception as exc:  # a failed notification never stops the miner
            results[name] = getattr(exc, "reason", None) and str(exc.reason) or f"{type(exc).__name__}: {exc}"

    picked = [channel for channel in channels(config) if wants(config, event, channel[0].lower())]
    threads = [threading.Thread(target=run, args=channel, daemon=True) for channel in picked]
    for thread in threads:
        thread.start()
    if wait:
        for thread in threads:
            thread.join(15)
    return results
