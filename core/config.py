"""Configuration management for KickDropsMiner"""
import json
import os
import uuid
from utils.helpers import CONFIG_FILE


class Config:
    """Manages application configuration and queue items"""
    
    def __init__(self):
        self.items = []
        self.chromedriver_path = None
        self.extension_path = None
        self.mute = True
        self.hide_player = False
        self.mini_player = False
        self.force_160p = False
        self.stream_quality = "160"
        self.dark_mode = True  # Dark by default
        self.theme_mode = "dark"  # auto | light | dark
        self.language = "en"  # default language code
        self.auto_start = False  # Auto-start queue on launch
        self.parallel_accounts = True  # one stream per account at the same time
        self.notifications = True  # Windows notifications for claims and login problems
        self.discord_webhook = ""  # Discord webhook URL for notifications (optional)
        self.show_in_viewer = True  # Docker: players stay on the virtual screen the viewer shows
        self.notify_events = {}  # {event: {"app"|"discord"|"pushover": bool}}; missing = on
        self.auto_add_games = []  # game names whose new drops are queued automatically
        self.auto_add_account = ""  # account those drops are added for ("" = first account)
        self.auto_added_ids = []  # campaigns added that way once (removing one keeps it out)
        self.pushover_user = ""  # Pushover user key (optional)
        self.pushover_token = ""  # Pushover application token (optional)
        self.profile_account = ""  # account whose level and streak the menu shows; empty = the first
        self.close_to_tray = True  # closing the window keeps the app running in the tray
        self.auto_claim_rewards = True  # claim Kick's daily/weekly/event reward cases
        self.farm_reward_cases = True  # watch a stream for reward cases when there is no drop to watch
        self.farm_channel = ""  # favourite channel for reward cases; empty = top live stream
        self.debug = False  # Debug messages disabled by default
        self.accounts = []
        self.default_account_id = None
        self.account_selection_mode = "default"  # default | ask
        self.load()

    def load(self):
        """Load configuration from file"""
        needs_save = False
        if os.path.exists(CONFIG_FILE):
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            self.items = data.get("items", [])
            # Migrate old items format to new format with campaign info
            for item in self.items:
                if not item.get("id"):
                    item["id"] = uuid.uuid4().hex
                    needs_save = True
                if "campaign_id" not in item:
                    item["campaign_id"] = None
                if "campaign_channels" not in item:
                    item["campaign_channels"] = []
                if "required_category_id" not in item:
                    item["required_category_id"] = None
                if "is_global_drop" not in item:
                    item["is_global_drop"] = False
                if "cumulative_time" not in item:
                    item["cumulative_time"] = 0
                if "campaign_name" not in item:
                    item["campaign_name"] = None
                if "game" not in item:
                    item["game"] = None
                if "reward_names" not in item:
                    item["reward_names"] = []
                if "progress_units" not in item:
                    item["progress_units"] = 0
                if "claimed" not in item:
                    item["claimed"] = False
                if "account_id" not in item:
                    item["account_id"] = None
                if "is_manual_link" not in item:
                    item["is_manual_link"] = not bool(item.get("campaign_id") or item.get("campaign_name"))
                if "drop_name" not in item:
                    item["drop_name"] = "Manual link" if item.get("is_manual_link") else None
                if "watched_seconds" not in item:
                    item["watched_seconds"] = int(item.get("cumulative_time", 0) or 0)
                # Add tried_channels tracking to prevent switching loops
                if "tried_channels" not in item:
                    item["tried_channels"] = []
            self.chromedriver_path = data.get("chromedriver_path")
            self.extension_path = data.get("extension_path")
            self.mute = data.get("mute", True)
            self.hide_player = data.get("hide_player", False)
            self.mini_player = data.get("mini_player", False)
            self.force_160p = data.get("force_160p", False)
            self.stream_quality = str(data.get("stream_quality") or ("160" if self.force_160p else "160"))
            if self.stream_quality not in {"160", "320", "480", "720", "1080"}:
                self.stream_quality = "160"
            self.dark_mode = data.get("dark_mode", True)
            self.theme_mode = data.get("theme_mode") or ("dark" if self.dark_mode else "light")
            if self.theme_mode not in {"auto", "light", "dark"}:
                self.theme_mode = "dark" if self.dark_mode else "light"
            self.language = data.get("language", "en")
            self.auto_start = data.get("auto_start", False)
            self.parallel_accounts = bool(data.get("parallel_accounts", True))
            self.notifications = bool(data.get("notifications", True))
            self.discord_webhook = str(data.get("discord_webhook") or "")
            self.show_in_viewer = bool(data.get("show_in_viewer", True))
            events = data.get("notify_events")
            self.notify_events = events if isinstance(events, dict) else {}
            games = data.get("auto_add_games")
            self.auto_add_games = [str(g) for g in games if str(g).strip()] if isinstance(games, list) else []
            self.auto_add_account = str(data.get("auto_add_account") or "")
            added = data.get("auto_added_ids")
            self.auto_added_ids = [str(i) for i in added][-500:] if isinstance(added, list) else []
            self.pushover_user = str(data.get("pushover_user") or "")
            self.pushover_token = str(data.get("pushover_token") or "")
            self.profile_account = str(data.get("profile_account") or "")
            self.close_to_tray = bool(data.get("close_to_tray", True))
            self.auto_claim_rewards = bool(data.get("auto_claim_rewards", True))
            self.farm_reward_cases = bool(data.get("farm_reward_cases", True))
            self.farm_channel = str(data.get("farm_channel") or "")
            self.debug = data.get("debug", False)
            self.accounts = data.get("accounts", [])
            self.default_account_id = data.get("default_account_id")
            self.account_selection_mode = data.get("account_selection_mode", "default")
            self._migrate_accounts()
            if needs_save:
                self.save()
        else:
            self.items = []
            self._migrate_accounts()

    def _migrate_accounts(self):
        if not isinstance(self.accounts, list):
            self.accounts = []
        normalized = []
        seen = set()
        for account in self.accounts:
            if not isinstance(account, dict):
                continue
            account_id = account.get("id")
            name = account.get("name")
            if not account_id or not name or account_id in seen:
                continue
            seen.add(account_id)
            entry = {"id": account_id, "name": name}
            if isinstance(account.get("kick_username"), str) and account["kick_username"].strip():
                entry["kick_username"] = account["kick_username"].strip()
            normalized.append(entry)
        self.accounts = normalized
        if not self.default_account_id or self.default_account_id not in {a["id"] for a in self.accounts}:
            self.default_account_id = self.accounts[0]["id"] if self.accounts else None

    def save(self):
        """Save configuration to file"""
        data = {
            "items": self.items,
            "chromedriver_path": self.chromedriver_path,
            "extension_path": self.extension_path,
            "mute": self.mute,
            "hide_player": self.hide_player,
            "mini_player": self.mini_player,
            "force_160p": self.force_160p,
            "stream_quality": self.stream_quality,
            "dark_mode": self.dark_mode,
            "theme_mode": self.theme_mode,
            "language": self.language,
            "auto_start": self.auto_start,
            "parallel_accounts": self.parallel_accounts,
            "notifications": self.notifications,
            "discord_webhook": self.discord_webhook,
            "show_in_viewer": self.show_in_viewer,
            "notify_events": self.notify_events,
            "auto_add_games": self.auto_add_games,
            "auto_add_account": self.auto_add_account,
            "auto_added_ids": self.auto_added_ids,
            "pushover_user": self.pushover_user,
            "pushover_token": self.pushover_token,
            "profile_account": self.profile_account,
            "close_to_tray": self.close_to_tray,
            "auto_claim_rewards": self.auto_claim_rewards,
            "farm_reward_cases": self.farm_reward_cases,
            "farm_channel": self.farm_channel,
            "debug": self.debug,
            "accounts": self.accounts,
            "default_account_id": self.default_account_id,
            "account_selection_mode": self.account_selection_mode,
        }
        config_dir = os.path.dirname(CONFIG_FILE)
        if config_dir:
            os.makedirs(config_dir, exist_ok=True)
        temp_file = f"{CONFIG_FILE}.tmp"
        with open(temp_file, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp_file, CONFIG_FILE)

    def add(
        self,
        url,
        minutes,
        campaign_id=None,
        campaign_channels=None,
        required_category_id=None,
        is_global_drop=False,
        campaign_name=None,
        game=None,
        reward_names=None,
        progress_units=0,
        claimed=False,
        account_id=None,
        is_manual_link=False,
        drop_name=None,
        campaign_starts_at=None,
        campaign_ends_at=None,
        reward_minutes=None,
    ):
        """Add item with optional campaign grouping"""
        item = {
            "id": uuid.uuid4().hex,
            "url": url,
            "minutes": minutes,
            "campaign_id": campaign_id,
            "campaign_channels": campaign_channels or [],
            "required_category_id": required_category_id,
            "is_global_drop": is_global_drop,
            "cumulative_time": 0,  # Track cumulative time across all streamers in campaign
            "campaign_name": campaign_name,
            "game": game,
            "reward_names": reward_names or [],
            "progress_units": progress_units,
            "claimed": claimed,
            "account_id": account_id or self.default_account_id,
            "is_manual_link": is_manual_link,
            "drop_name": drop_name,
            "campaign_starts_at": campaign_starts_at,
            "campaign_ends_at": campaign_ends_at,
            "reward_minutes": reward_minutes or [],
            "watched_seconds": 0,
            "tried_channels": [],
        }
        self.items.append(item)
        self.save()

    def remove(self, idx):
        """Remove item at index"""
        del self.items[idx]
        self.save()

    def set_kick_username(self, account_id, username):
        """Remember the account's Kick user name; the shown name is only changed while it was not chosen by hand."""
        username = (username or "").strip()
        for account in self.accounts:
            if account["id"] == account_id and username:
                previous = account.get("kick_username")
                if account.get("kick_username") == username:
                    return False
                account["kick_username"] = username
                if previous and account.get("name") == previous:
                    account["name"] = username
                self.save()
                return True
        return False

    def add_account(self, name, kick_username=None):
        base = "".join(ch.lower() if ch.isalnum() else "_" for ch in name).strip("_") or "account"
        existing = {account["id"] for account in self.accounts}
        account_id = base
        n = 2
        while account_id in existing:
            account_id = f"{base}_{n}"
            n += 1
        account = {"id": account_id, "name": name}
        if kick_username:
            account["kick_username"] = kick_username
        self.accounts.append(account)
        if not self.default_account_id:
            self.default_account_id = account_id
        self.save()
        return account_id

    def remove_account(self, account_id):
        self.accounts = [account for account in self.accounts if account["id"] != account_id]
        replacement_id = self.accounts[0]["id"] if self.accounts else None
        if self.default_account_id == account_id:
            self.default_account_id = replacement_id
        for item in self.items:
            if item.get("account_id") == account_id:
                item["account_id"] = self.default_account_id
        self.save()
        return True

    def update_account_name(self, account_id, name):
        clean_name = (name or "").strip()
        if not clean_name:
            return False
        for account in self.accounts:
            if account["id"] == account_id:
                account["name"] = clean_name
                self.save()
                return True
        return False

