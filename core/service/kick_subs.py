"""Kick subscriptions (gifted and your own) on the Subscriptions page, checked every 30 minutes."""

from .common import *  # noqa: F401,F403
from core import api

KICK_SUBS_URL = "https://kick.com/api/v2/user/subscriptions"
KICK_SUBS_SECONDS = 30 * 60
KICK_SUBS_STATE = os.path.join(DATA_DIR, "kick_subs_state.json")


def _first(item, *paths):
    """The first value found at any of the dotted paths."""
    for path in paths:
        value = item
        for part in path.split("."):
            value = value.get(part) if isinstance(value, dict) else None
        if value not in (None, "", [], {}):
            return value
    return None


def _utc(text):
    if not text:
        return ""
    try:
        when = datetime.fromisoformat(str(text).replace("Z", "+00:00").replace(" ", "T"))
    except ValueError:
        return ""
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")


def _shape(value, depth=0):
    """Field names only (never values), to see what Kick sends without logging anything personal."""
    if depth > 3:
        return "…"
    if isinstance(value, dict):
        return {key: _shape(val, depth + 1) for key, val in list(value.items())[:25]}
    if isinstance(value, list):
        return [_shape(value[0], depth + 1)] if value else []
    return type(value).__name__


def parse_kick_subscriptions(payload, account):
    """Kick's answer as subscription entries. Kick doesn't document this list, so the usual names are tried."""
    items = payload
    if isinstance(payload, dict):
        items = _first(payload, "data.subscriptions", "data", "subscriptions", "items") or []
    if not isinstance(items, list):
        return []
    subs = []
    for item in items:
        if not isinstance(item, dict):
            continue
        channel = _first(item, "channel.user.username", "channel.username", "channel.slug", "channel_slug",
                         "channel_name", "streamer.username", "slug")
        ends = _utc(_first(item, "expires_at", "ends_at", "end_date", "expiration_date", "expires", "renews_at",
                           "next_billing_date", "current_period_end"))
        if not channel or not ends:
            continue
        gifter = _first(item, "gifter.username", "gifted_by.username", "gifted_by", "gifter_username", "sender.username")
        is_gift = bool(gifter) or bool(_first(item, "is_gift", "gifted", "is_gifted")) or \
            str(_first(item, "type", "source") or "").lower() in ("gift", "gifted")
        tier = _first(item, "tier", "level", "subscription_tier")
        kind = "gift" if is_gift else "paid"
        sub_id = str(_first(item, "id", "subscription_id") or "")
        key = f"kick|{account}|{str(channel).lower()}|{ends[:16]}" if is_gift else \
            f"kick|{account}|{str(channel).lower()}|paid|{sub_id or ends[:7]}"
        subs.append({
            "key": key, "platform": "kick", "kind": kind, "account": account, "channel": str(channel),
            "tier": f"Tier {tier}" if isinstance(tier, int) or str(tier).isdigit() else str(tier or ""),
            "gifter": str(gifter or "") if not isinstance(gifter, dict) else str(gifter.get("username") or ""),
            "received_at": _utc(_first(item, "created_at", "started_at", "start_date")), "ends_at": ends,
            "renews": bool(_first(item, "auto_renew", "renews", "is_recurring")) and not is_gift,
            "source": "kick", "update": not is_gift,
        })
    return subs


class KickSubsMixin:
    """Part of WinUIBackend."""

    def _kick_subs_init(self):
        threading.Thread(target=self._kick_subs_loop, name="kick-subs", daemon=True).start()

    def _kick_subs_loop(self):
        time.sleep(45)
        while not getattr(self, "_shutting_down", False):
            for account in list(getattr(self.config, "accounts", []) or []):
                if account.get("id"):
                    try:
                        self._sync_kick_subs(account["id"], account.get("name") or account["id"])
                    except Exception as exc:
                        debug_print(f"DEBUG: Kick subscriptions for {account.get('id')} failed: {exc}")
            for _ in range(KICK_SUBS_SECONDS // 5):
                if getattr(self, "_shutting_down", False):
                    return
                time.sleep(5)

    def _sync_kick_subs(self, account_id, name):
        status, payload = api.kick_api_request(KICK_SUBS_URL, account_id=account_id, auth=True)
        if status != 200 or payload is None:
            return None
        state = _read_state()
        seen = state.setdefault("shape_logged", [])
        if account_id not in seen:  # once: what the list looks like, to check the reading
            seen.append(account_id)
            debug_print(f"DEBUG: Kick subscriptions answer looks like {json.dumps(_shape(payload))[:1500]}")
        subs = parse_kick_subscriptions(payload, str(name).lower())
        synced = state.setdefault("synced", [])
        first = account_id not in synced
        added = self.add_subscriptions(subs, notify_new=not first)
        if first:
            synced.append(account_id)
        _write_state(state)
        for sub in added:
            if sub["kind"] == "gift" and not first:
                self._log(f"🎁 [{name}] Gift sub from {sub['gifter'] or 'someone'} for {sub['channel']} on Kick",
                          "Subscriptions", sub["channel"], platform="kick")
        return subs


def _read_state():
    try:
        with open(KICK_SUBS_STATE, encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_state(state):
    os.makedirs(os.path.dirname(KICK_SUBS_STATE), exist_ok=True)
    with open(KICK_SUBS_STATE + ".tmp", "w", encoding="utf-8") as handle:
        json.dump(state, handle)
    os.replace(KICK_SUBS_STATE + ".tmp", KICK_SUBS_STATE)
