"""Send the miner's notifications to Discord (webhook) and Pushover.

Both are optional and set in Settings. Messages carry only what the app shows
itself (claimed rewards, login needed, queue finished), never a login.
"""
import json
import threading
import urllib.parse
import urllib.request

PUSHOVER_URL = "https://api.pushover.net/1/messages.json"


def _post(url, body, content_type, timeout=10):
    request = urllib.request.Request(url, data=body, headers={"Content-Type": content_type,
                                                              "User-Agent": "KickDropsMiner"}, method="POST")
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.status


def is_discord_webhook(url):
    parsed = urllib.parse.urlparse((url or "").strip())
    return parsed.scheme == "https" and parsed.hostname in ("discord.com", "discordapp.com", "ptb.discord.com",
                                                             "canary.discord.com") and parsed.path.startswith("/api/webhooks/")


def send_discord(webhook, title, message):
    body = json.dumps({"username": "Kick Drop Miner", "content": f"**{title}**\n{message}"[:1900]}).encode("utf-8")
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


def send_all(config, title, message, wait=False):
    """Send to every configured channel. With wait, returns {channel: error or ""}."""
    results = {}

    def run(name, send):
        try:
            send(title, message)
            results[name] = ""
        except Exception as exc:  # a failed notification never stops the miner
            results[name] = getattr(exc, "reason", None) and str(exc.reason) or f"{type(exc).__name__}: {exc}"

    threads = [threading.Thread(target=run, args=channel, daemon=True) for channel in channels(config)]
    for thread in threads:
        thread.start()
    if wait:
        for thread in threads:
            thread.join(15)
    return results
