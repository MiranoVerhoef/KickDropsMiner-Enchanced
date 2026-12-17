"""Moving accounts, the queue and settings between installs (Windows app and Docker)."""
from __future__ import annotations

from core.service.common import *  # noqa: F401,F403  (imports and constants shared by the backend)
from utils.helpers import COOKIES_DIR

EXPORT_FORMAT = "kick-drop-miner-export"
EXPORT_VERSION = 1
# Settings that point at files or windows on one machine stay where they are.
LOCAL_SETTINGS = {"chromedriver_path", "extension_path", "hide_player", "mini_player", "close_to_tray",
                  "accounts", "items", "default_account_id", "auto_added_ids"}


def _account_cookie_dir(account_id):
    safe = str(account_id).replace(":", "_").replace("/", "_").replace("\\", "_")
    return os.path.join(COOKIES_DIR, "accounts", safe)


class TransferMixin:
    """Part of WinUIBackend: export to one file, and import it in another install."""

    def export_data(self, _payload=None):
        """Everything needed to continue elsewhere: accounts with their saved Kick login, queue, settings.

        The file holds the Kick sign-in tokens of every account: whoever has it can use them.
        """
        with self._lock:
            config = {key: value for key, value in vars(self.config).items()
                      if not key.startswith("_") and isinstance(value, (str, int, float, bool, list, dict, type(None)))}
            accounts = [dict(a) for a in self.config.accounts]
            items = [dict(i) for i in self.config.items]
        cookies = {}
        for account in accounts:
            folder = _account_cookie_dir(account.get("id"))
            files = {}
            if os.path.isdir(folder):
                for name in sorted(os.listdir(folder)):
                    if not name.endswith(".json"):
                        continue
                    try:
                        with open(os.path.join(folder, name), encoding="utf-8") as file:
                            files[name] = json.load(file)
                    except (OSError, ValueError):
                        continue
            if files:
                cookies[account.get("id")] = files
        bundle = {
            "format": EXPORT_FORMAT,
            "version": EXPORT_VERSION,
            "exported_at": datetime.now(timezone.utc).isoformat(),
            "settings": {k: v for k, v in config.items() if k not in LOCAL_SETTINGS},
            "accounts": accounts,
            "items": items,
            "cookies": cookies,
        }
        return {"ok": True, "data": bundle,
                "summary": f"{len(accounts)} account(s), {len(items)} queued drop(s), settings"}

    def import_data(self, payload):
        """Add the accounts, drops and settings of an export. Accounts and drops already here are kept."""
        data = (payload or {}).get("data")
        if isinstance(data, str):
            try:
                data = json.loads(data)
            except ValueError:
                return {"ok": False, "error": "That is not a StreamDrop Miner export file."}
        if not isinstance(data, dict) or data.get("format") != EXPORT_FORMAT:
            return {"ok": False, "error": "That is not a StreamDrop Miner export file."}
        if int(data.get("version") or 0) > EXPORT_VERSION:
            return {"ok": False, "error": "This export comes from a newer version; update this app first."}

        accounts = [a for a in data.get("accounts") or [] if isinstance(a, dict) and a.get("id")]
        items = [i for i in data.get("items") or [] if isinstance(i, dict)]
        settings = data.get("settings") if isinstance(data.get("settings"), dict) else {}
        cookies = data.get("cookies") if isinstance(data.get("cookies"), dict) else {}
        with self._lock:
            known = {a.get("id") for a in self.config.accounts}
            new_accounts = [a for a in accounts if a.get("id") not in known]
            self.config.accounts.extend(new_accounts)
            if not self.config.default_account_id and self.config.accounts:
                self.config.default_account_id = self.config.accounts[0].get("id")
            account_ids = {a.get("id") for a in self.config.accounts}

            # Saved Kick logins: the imported one replaces an older one for the same account.
            logins = 0
            for account_id, files in cookies.items():
                if account_id not in account_ids or not isinstance(files, dict):
                    continue
                folder = _account_cookie_dir(account_id)
                os.makedirs(folder, exist_ok=True)
                for name, content in files.items():
                    if not (isinstance(name, str) and name.endswith(".json") and os.path.basename(name) == name):
                        continue
                    with open(os.path.join(folder, name), "w", encoding="utf-8") as file:
                        json.dump(content, file)
                    logins += 1
                self._cookie_status_cache.pop(account_id, None)

            queued = {(i.get("campaign_id"), i.get("account_id")) for i in self.config.items if i.get("campaign_id")}
            queued_ids = {i.get("id") for i in self.config.items}
            added_items = 0
            for item in items:
                key = (item.get("campaign_id"), item.get("account_id"))
                if item.get("id") in queued_ids or (item.get("campaign_id") and key in queued):
                    continue
                if item.get("account_id") and item.get("account_id") not in account_ids:
                    continue
                item = dict(item)
                item.setdefault("id", uuid.uuid4().hex)
                self.config.items.append(item)
                added_items += 1

            changed_settings = 0
            for key, value in settings.items():
                if key in LOCAL_SETTINGS or key.startswith("_") or not hasattr(self.config, key):
                    continue
                current = getattr(self.config, key)
                if current is not None and value is not None and type(current) is not type(value):
                    continue
                if current != value:
                    setattr(self.config, key, value)
                    changed_settings += 1
            self.config.save()
            self._log(f"Imported {len(new_accounts)} account(s), {added_items} drop(s) and {changed_settings} setting(s)",
                      "Settings", "")
            self._emit_state()
            # Named apart from state()'s own "accounts", "items" and "settings".
            result = {**self.state(), "ok": True, "imported_accounts": len(new_accounts), "imported_logins": logins,
                      "imported_items": added_items, "imported_settings": changed_settings}
        threading.Thread(target=self._check_accounts, daemon=True).start()
        return result

    def add_auto_games_now(self, _payload=None):
        """Run auto-add right away (after the game list changed)."""
        added = self._auto_add_drops()
        with self._lock:
            return {"ok": True, "added": added, **self.state()}
