"""Settings, accounts and the drop queue, kept in config.json."""
import json
import os
import uuid

from utils.helpers import CONFIG_FILE

QUALITIES = ("160", "320", "480", "720", "1080")
THEMES = ("auto", "light", "dark")
KEEP_AUTO_ADDED = 500  # campaign ids remembered as "added automatically once"


def _text(value):
    return str(value or "")


def _flag(value):
    return bool(value)


def _seconds(value):
    try:
        return max(0, min(900, int(value)))
    except (TypeError, ValueError):
        return 60


def _as_is(value):
    return value


def _ids(value):
    """A list of ids as strings, each once, in order."""
    out = []
    for item in value if isinstance(value, list) else []:
        if item not in (None, "") and str(item) not in out:
            out.append(str(item))
    return out[:200]


def _quality(value):
    value = str(value or "160")
    return value if value in QUALITIES else "160"


def _event_table(value):
    return value if isinstance(value, dict) else {}


def _game_names(value):
    return [str(name) for name in value if str(name).strip()] if isinstance(value, list) else []


def _recent_ids(value):
    return [str(i) for i in value][-KEEP_AUTO_ADDED:] if isinstance(value, list) else []


BET_DEFAULTS = {"strategy": "SMART", "percentage": 5, "percentage_gap": 20, "max_points": 50000,
                "minimum_points": 0, "stealth_mode": True, "delay_mode": "FROM_END", "delay": 6}


def _bet(value):
    """Prediction settings: known keys only, the old miner's defaults for the rest."""
    result = dict(BET_DEFAULTS)
    if isinstance(value, dict):
        for key, default in BET_DEFAULTS.items():
            got = value.get(key)
            if isinstance(default, bool):
                if isinstance(got, bool):
                    result[key] = got
            elif isinstance(default, int):
                if isinstance(got, (int, float)) and not isinstance(got, bool) and got >= 0:
                    result[key] = int(got)
            elif isinstance(got, str) and got.strip():
                result[key] = got.strip().upper()
    return result


# name: (default, how a saved value is read back). Order is the order in config.json.
SETTINGS = {
    "chromedriver_path": (None, _as_is),
    "extension_path": (None, _as_is),
    "mute": (True, _as_is),
    "hide_player": (False, _as_is),
    "mini_player": (False, _as_is),
    "light_mode": (True, _flag),  # watch Kick without Chrome (falls back to Chrome when Kick stops counting)
    "force_160p": (False, _as_is),
    "stream_quality": ("160", _quality),
    "dark_mode": (True, _as_is),
    "theme_mode": ("", _as_is),  # "" until set: _settle() then follows dark_mode
    "language": ("en", _as_is),
    "auto_start": (False, _as_is),
    "parallel_accounts": (True, _flag),  # one stream per account at the same time
    "notifications": (True, _flag),
    "notify_kick": (True, _flag),  # notifications about Kick
    "notify_twitch": (True, _flag),  # notifications about Twitch
    "notify_batch_seconds": (60, _seconds),  # Discord/Pushover: combine messages this long
    "discord_webhook": ("", _text),
    "show_in_viewer": (True, _flag),  # Docker: players stay on the screen the viewer shows
    "notify_pwa_first": (False, _flag),  # Discord/Pushover only when no installed app (PWA) got the push
    "notify_events": ({}, _event_table),  # {event: {channel: on}}; missing means on
    "auto_add_games": ([], _game_names),  # games whose new drops are queued automatically
    "auto_add_account": ("", _text),  # their account ("" = the first)
    "auto_added_ids": ([], _recent_ids),  # added that way once; removing one keeps it out
    "pushover_user": ("", _text),
    "pushover_token": ("", _text),
    "profile_account": ("", _text),  # whose level and streak the menu shows ("" = the first)
    "close_to_tray": (True, _flag),
    "auto_claim_rewards": (True, _flag),  # Kick's daily, weekly and event reward cases
    "farm_reward_cases": (True, _flag),  # watch for reward cases when no drop needs watching
    "farm_channel": ("", _text),  # favourite channel for that ("" = top live stream)
    # Twitch channel points (all followed channels; watch time on 2 at a time per account)
    "twitch_points": (True, _flag),
    "twitch_bonus_chests": (True, _flag),  # +50 chests and moments
    "twitch_follow_raids": (True, _flag),
    "twitch_watch_streaks": (True, _flag),
    "twitch_chat": (True, _flag),  # sit in chat without typing
    "twitch_predictions": (True, _flag),
    "twitch_drops": (True, _flag),  # watch for Twitch drops on followed channels and claim them
    "twitch_drops_all": (False, _flag),  # also every other game's drops, on channels you don't follow
    "twitch_added_drops": ([], _ids),  # campaigns added on Browse drops: farmed first, on any channel
    "twitch_drop_order": ([], _ids),  # your priority order of Twitch campaigns (the arrows on the Main menu)
    "twitch_drops_followed_only": (False, _flag),
    "twitch_drops_paused": (False, _flag),
    "twitch_reward_alerts": ([], _as_is),  # [{account, channel, reward_id, title, cost, notified}]: tell me at this many points
    "twitch_manual": ([], _as_is),  # Add link: [{id, channel, account, minutes, watched}] Twitch channels to watch  # Stop queue on the Main menu stops Twitch drops too (points go on)  # drops only on channels you follow (added ones excepted)
    "twitch_bet": (dict(BET_DEFAULTS), _bet),
    "debug": (False, _as_is),
    "accounts": ([], _as_is),  # tidied in _tidy_accounts()
    "twitch_accounts": ([], _as_is),  # [{login, user_id, name}]; sign-ins are in twitch/accounts/<login>.json
    "default_account_id": (None, _as_is),
    "account_selection_mode": ("default", _as_is),
}


def _fresh(default):
    """A new copy of a list or dict default, so instances never share one."""
    return type(default)() if isinstance(default, (list, dict)) else default


def _fill_item(item):
    """Give a queue item from an older version every field this one expects.

    Returns True when it had no id yet (the file is then saved once with the new ids).
    """
    new_id = not item.get("id")
    if new_id:
        item["id"] = uuid.uuid4().hex
    for key, value in (("campaign_id", None), ("campaign_channels", []), ("required_category_id", None),
                       ("is_global_drop", False), ("cumulative_time", 0), ("campaign_name", None),
                       ("game", None), ("reward_names", []), ("progress_units", 0), ("claimed", False),
                       ("account_id", None), ("tried_channels", [])):
        item.setdefault(key, value)
    # A link added by hand has no campaign; older versions did not mark it.
    item.setdefault("is_manual_link", not (item.get("campaign_id") or item.get("campaign_name")))
    item.setdefault("drop_name", "Manual link" if item["is_manual_link"] else None)
    item.setdefault("watched_seconds", int(item.get("cumulative_time") or 0))
    return new_id


class Config:
    """The app's settings, Kick accounts and queue, with load and save."""

    def __init__(self):
        for name, (default, _read) in SETTINGS.items():
            setattr(self, name, _fresh(default))
        self.items = []
        self.load()

    # ---- file ----------------------------------------------------------------------------

    def load(self):
        data = None
        if os.path.exists(CONFIG_FILE):
            with open(CONFIG_FILE, "r", encoding="utf-8") as file:
                data = json.load(file)
        if not isinstance(data, dict):
            self.items = []
            self._settle()
            self._tidy_accounts()
            return
        self.items = data.get("items", [])
        ids_added = [_fill_item(item) for item in self.items]
        for name, (default, read) in SETTINGS.items():
            setattr(self, name, read(data[name]) if name in data else _fresh(default))
        self._settle()
        self._tidy_accounts()
        if any(ids_added):
            self.save()

    def _settle(self):
        """Settings that depend on each other."""
        # No theme saved (older versions) or an unknown one: follow the dark-mode switch.
        if self.theme_mode not in THEMES:
            self.theme_mode = "dark" if self.dark_mode else "light"

    def save(self):
        """Write config.json in one step (a temporary file is swapped in), so a crash never leaves half a file."""
        data = {"items": self.items}
        data.update({name: getattr(self, name) for name in SETTINGS})
        folder = os.path.dirname(CONFIG_FILE)
        if folder:
            os.makedirs(folder, exist_ok=True)
        partial = CONFIG_FILE + ".tmp"
        with open(partial, "w", encoding="utf-8") as file:
            json.dump(data, file, indent=2)
            file.flush()
            os.fsync(file.fileno())
        os.replace(partial, CONFIG_FILE)

    # ---- queue -----------------------------------------------------------------------------

    def add(self, url, minutes, campaign_id=None, campaign_channels=None, required_category_id=None,
            is_global_drop=False, campaign_name=None, game=None, reward_names=None, progress_units=0,
            claimed=False, account_id=None, is_manual_link=False, drop_name=None,
            campaign_starts_at=None, campaign_ends_at=None, reward_minutes=None):
        """Put a drop (or a link added by hand) at the end of the queue."""
        self.items.append(dict(
            id=uuid.uuid4().hex, url=url, minutes=minutes, account_id=account_id or self.default_account_id,
            # the drop
            campaign_id=campaign_id, campaign_name=campaign_name, drop_name=drop_name, game=game,
            is_manual_link=is_manual_link, is_global_drop=is_global_drop,
            campaign_starts_at=campaign_starts_at, campaign_ends_at=campaign_ends_at,
            required_category_id=required_category_id, campaign_channels=list(campaign_channels or ()),
            reward_names=list(reward_names or ()), reward_minutes=list(reward_minutes or ()),
            # how far it is
            progress_units=progress_units, claimed=claimed, watched_seconds=0,
            cumulative_time=0,  # watched across every streamer of the campaign (global drops)
            tried_channels=[],
        ))
        self.save()

    def remove(self, idx):
        del self.items[idx]
        self.save()

    # ---- accounts --------------------------------------------------------------------------

    def _tidy_accounts(self):
        """Keep only accounts with an id and a name (once each), and a default that exists."""
        tidy, seen = [], set()
        for account in self.accounts if isinstance(self.accounts, list) else []:
            if not isinstance(account, dict):
                continue
            account_id, name = account.get("id"), account.get("name")
            if not account_id or not name or account_id in seen:
                continue
            seen.add(account_id)
            entry = {"id": account_id, "name": name}
            username = account.get("kick_username")
            if isinstance(username, str) and username.strip():
                entry["kick_username"] = username.strip()
            tidy.append(entry)
        self.accounts = tidy
        if self.default_account_id not in seen:
            self.default_account_id = tidy[0]["id"] if tidy else None

    # Older name, kept for callers.
    _migrate_accounts = _tidy_accounts

    def _account(self, account_id):
        return next((a for a in self.accounts if a["id"] == account_id), None)

    def add_account(self, name, kick_username=None):
        """Add an account; its id is made from the name (rust_fan, rust_fan_2, ...)."""
        base = "".join(c.lower() if c.isalnum() else "_" for c in name).strip("_") or "account"
        taken = {a["id"] for a in self.accounts}
        account_id, n = base, 2
        while account_id in taken:
            account_id, n = f"{base}_{n}", n + 1
        account = {"id": account_id, "name": name}
        if kick_username:
            account["kick_username"] = kick_username
        self.accounts.append(account)
        self.default_account_id = self.default_account_id or account_id
        self.save()
        return account_id

    def remove_account(self, account_id):
        """Remove an account; its drops move to the (new) default account."""
        self.accounts = [a for a in self.accounts if a["id"] != account_id]
        if self.default_account_id == account_id:
            self.default_account_id = self.accounts[0]["id"] if self.accounts else None
        for item in self.items:
            if item.get("account_id") == account_id:
                item["account_id"] = self.default_account_id
        self.save()
        return True

    def update_account_name(self, account_id, name):
        name = (name or "").strip()
        account = self._account(account_id)
        if not name or account is None:
            return False
        account["name"] = name
        self.save()
        return True

    def set_kick_username(self, account_id, username):
        """Remember an account's Kick user name.

        The name shown in the app follows it only while that name was the old user name (not
        one picked by hand). Returns True when something changed.
        """
        username = (username or "").strip()
        account = self._account(account_id)
        if not username or account is None or account.get("kick_username") == username:
            return False
        previous = account.get("kick_username")
        account["kick_username"] = username
        if previous and account.get("name") == previous:
            account["name"] = username
        self.save()
        return True
