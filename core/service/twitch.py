"""Twitch accounts: sign-in with a code at twitch.tv/activate, and a points miner per account."""
from __future__ import annotations

from core.service.common import *  # noqa: F401,F403  (imports and constants shared by the backend)
from core.twitch import client as tw
from core.twitch.miner import TwitchMiner

TWITCH_ACCOUNTS_DIR = os.path.join(DATA_DIR, "twitch", "accounts")
POINTS_EMIT_SECONDS = 20  # the Points page refreshes at most this often from live points
TWITCH_DROPS_CACHE = "twitch_drops_cache.json"  # Browse drops' Twitch list, as last seen


class TokenStore:
    """One account's Twitch sign-in, in its own file (like the Kick cookies)."""

    def __init__(self, login):
        self.path = os.path.join(TWITCH_ACCOUNTS_DIR, f"{login.lower()}.json")
        self._lock = threading.Lock()

    def load(self):
        with self._lock:
            try:
                with open(self.path, encoding="utf-8") as handle:
                    data = json.load(handle)
                return data if isinstance(data, dict) else {}
            except (OSError, ValueError):
                return {}

    def save(self, data):
        with self._lock:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as handle:
                json.dump(data, handle, indent=2)
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            os.replace(tmp, self.path)

    def delete(self):
        try:
            os.remove(self.path)
        except OSError:
            pass


class TwitchMixin:
    """Part of WinUIBackend: Twitch accounts and their channel points."""

    def _twitch_init(self):
        self._twitch_miners = {}  # login -> TwitchMiner
        self._twitch_pending = {}  # login id -> {"cancel": Event}
        self._twitch_points_emitted = 0.0
        threading.Thread(target=self._twitch_start_later, daemon=True).start()

    def _twitch_start_later(self):
        time.sleep(3)
        self._twitch_sync_miners()
        threading.Thread(target=self._twitch_alias_loop, name="twitch-alias", daemon=True).start()

    def _twitch_alias_loop(self):
        """An imported account that is really a signed-in one gets merged into it (once its balances are in)."""
        time.sleep(90)
        while not getattr(self, "_shutting_down", False):
            for account in list(self._twitch_accounts()):
                login = str(account.get("login") or "")
                if not login:
                    continue
                try:
                    self._twitch_find_alias(login)
                except Exception as exc:
                    self._log(f"Twitch import: couldn't check imported history for {login}: {exc}", "Points", "", platform="twitch")
            time.sleep(30 * 60)

    # ---- accounts in the state -------------------------------------------------------------

    def _twitch_accounts(self):
        accounts = getattr(self.config, "twitch_accounts", None)
        return accounts if isinstance(accounts, list) else []

    def twitch_accounts_state(self):
        rows = []
        for account in self._twitch_accounts():
            login = account.get("login", "")
            miner = getattr(self, "_twitch_miners", {}).get(login)
            status = miner.status() if miner else {}
            if not miner:
                state = "off" if not getattr(self.config, "twitch_points", True) else "starting"
            else:
                state = status.get("state", "starting")
            rows.append({
                "id": f"twitch:{login}", "login": login, "name": account.get("label") or account.get("name") or login,
                "platform": "twitch",
                "state": state, "error": status.get("error", ""), "channels": status.get("channels", 0),
                "online": status.get("online", 0), "watching": status.get("watching", []),
            })
        return rows

    # ---- sign-in -------------------------------------------------------------------------

    def twitch_login_start(self, _payload=None):
        device_id = tw.new_device_id()
        try:
            code = tw.start_device_login(device_id)
        except tw.TwitchError as exc:
            return {"ok": False, "error": str(exc)}
        login_id = uuid.uuid4().hex
        cancel = threading.Event()
        self._twitch_pending[login_id] = {"cancel": cancel}
        threading.Thread(target=self._twitch_wait_for_code, args=(login_id, device_id, code, cancel),
                         daemon=True).start()
        self._log(f"Twitch sign-in: open {code['verification_uri']} and enter {code['user_code']}", "Accounts", "", platform="twitch")
        return {"ok": True, "login_id": login_id, "user_code": code["user_code"],
                "verification_uri": code["verification_uri"], "expires_in": int(code["expires_in"])}

    def twitch_login_cancel(self, payload):
        pending = self._twitch_pending.pop((payload or {}).get("login_id"), None)
        if pending:
            pending["cancel"].set()
        return {"ok": True}

    def _twitch_wait_for_code(self, login_id, device_id, code, cancel):
        deadline = time.monotonic() + int(code["expires_in"])
        interval = max(2, int(code.get("interval") or 5))
        try:
            while not cancel.wait(interval):
                if time.monotonic() > deadline:
                    raise tw.TwitchError("The code expired. Start the sign-in again.")
                token = tw.poll_device_login(device_id, code["device_code"])
                if token:
                    who = tw.validate(token["access_token"])
                    self._twitch_add_account(who, token, device_id)
                    self.emit({"type": "twitch_login", "ok": True, "login_id": login_id, "login": who["login"]})
                    return
        except tw.TwitchError as exc:
            self.emit({"type": "twitch_login", "ok": False, "login_id": login_id, "error": str(exc)})
        finally:
            self._twitch_pending.pop(login_id, None)

    def _twitch_add_account(self, who, token, device_id):
        login = who["login"].lower()
        TokenStore(login).save({"access_token": token["access_token"], "refresh_token": token.get("refresh_token", ""),
                                "device_id": device_id, "login": login, "user_id": who["user_id"],
                                "subs_synced": bool((TokenStore(login).load() or {}).get("subs_synced"))})
        with self._lock:
            accounts = [a for a in self._twitch_accounts() if a.get("login") != login]
            accounts.append({"login": login, "user_id": who["user_id"], "name": who["login"]})
            self.config.twitch_accounts = accounts
            self.config.save()
        self._log(f"Signed in to Twitch as {login}", "Accounts", login, platform="twitch")
        old = self._twitch_miners.pop(login, None)
        if old:
            old.stop()
        self._twitch_sync_miners()
        self._emit_state()

    def _twitch_manual(self):
        entries = getattr(self.config, "twitch_manual", None)
        return entries if isinstance(entries, list) else []

    def add_twitch_link(self, channel, minutes, account=None):
        """Add link with a twitch.tv address: watch that channel for the minutes given (0: until removed)."""
        channel = channel.strip().strip("/").lower()
        logins = [a.get("login") for a in self._twitch_accounts() if a.get("login")]
        if not logins:
            return {"ok": False, "error": "Add a Twitch account first"}
        account = account if account in logins else logins[0]
        with self._lock:
            entries = [e for e in self._twitch_manual() if not (e.get("channel") == channel and e.get("account") == account)]
            entries.append({"id": uuid.uuid4().hex, "channel": channel, "account": account,
                            "minutes": max(0, int(minutes or 0)), "watched": 0})
            self.config.twitch_manual = entries
            self.config.save()
        self._log(f"Added {channel} to watch on Twitch ({account})", "Queue", channel, platform="twitch")
        miner = getattr(self, "_twitch_miners", {}).get(account)
        if miner:
            miner.drops_changed()
        return {"ok": True, **self.state()}

    def remove_twitch_link(self, payload):
        entry_id = str((payload or {}).get("id") or "")
        with self._lock:
            self.config.twitch_manual = [e for e in self._twitch_manual() if e.get("id") != entry_id]
            self.config.save()
        for miner in list(getattr(self, "_twitch_miners", {}).values()):
            miner.drops_changed()
        return {"ok": True, **self.state()}

    def _twitch_manual_watched(self, account, channel, seconds):
        """Count watch time for an Add link channel; drop it when its minutes are done."""
        finished = None
        with self._lock:
            keep = []
            for e in self._twitch_manual():
                if e.get("account") == account and e.get("channel") == channel:
                    e["watched"] = int(e.get("watched") or 0) + int(seconds)
                    if e.get("minutes") and e["watched"] >= e["minutes"] * 60:
                        finished = e
                        continue
                keep.append(e)
            self.config.twitch_manual = keep
            if finished or int(time.time()) % 60 < 25:
                self.config.save()
        if finished:
            self._log(f"Watched {channel} for {finished['minutes']} minutes on Twitch, done", "Queue", channel, platform="twitch")
        self._emit_state()

    def _twitch_drops_running(self, running):
        """Start/Stop queue: Twitch drops follow the Kick queue; channel points keep going."""
        if getattr(self, "_shutting_down", False):
            return  # closing the app isn't the user stopping the queue
        if bool(getattr(self.config, "twitch_drops_paused", False)) == (not running):
            return
        self.config.twitch_drops_paused = not running
        self.config.save()
        if getattr(self, "_twitch_miners", None):
            self._log("Twitch drops " + ("started" if running else "stopped; channel points keep going"),
                      "Queue", "", platform="twitch")
        for miner in list(getattr(self, "_twitch_miners", {}).values()):
            miner.drops_paused(not running)
        self._emit_state()

    def _twitch_skip(self):
        """Skip creator for Twitch: the names of the drop channels left."""
        return [name for name in (m.skip_drop_channel() for m in list(getattr(self, "_twitch_miners", {}).values())) if name]

    def twitch_rename_account(self, payload):
        """The name shown here; the Twitch account itself stays as it is."""
        login = str((payload or {}).get("login") or "").lower()
        name = str((payload or {}).get("name") or "").strip()[:60]
        with self._lock:
            for account in self._twitch_accounts():
                if account.get("login") == login:
                    account["label"] = name
                    self.config.save()
                    break
            else:
                return {"ok": False, "error": "Missing account"}
        return {"ok": True, **self.state()}

    def twitch_remove_account(self, payload):
        login = str((payload or {}).get("login") or "").lower()
        if not login:
            return {"ok": False, "error": "Missing account"}
        miner = self._twitch_miners.pop(login, None)
        if miner:
            miner.stop()
        with self._lock:
            self.config.twitch_accounts = [a for a in self._twitch_accounts() if a.get("login") != login]
            self.config.save()
        TokenStore(login).delete()
        self._log(f"Removed Twitch account {login} (its points history stays)", "Accounts", login, platform="twitch")
        return {"ok": True, **self.state()}

    # ---- miners --------------------------------------------------------------------------

    def _twitch_settings(self):
        settings = {key: bool(getattr(self.config, key, True)) for key in (
            "twitch_points", "twitch_bonus_chests", "twitch_follow_raids", "twitch_watch_streaks", "twitch_chat",
            "twitch_predictions", "twitch_drops")}
        settings["twitch_drops_all"] = bool(getattr(self.config, "twitch_drops_all", False))
        settings["twitch_added_drops"] = list(getattr(self.config, "twitch_added_drops", []) or [])
        settings["twitch_drop_order"] = list(getattr(self.config, "twitch_drop_order", []) or [])
        settings["twitch_drops_followed_only"] = bool(getattr(self.config, "twitch_drops_followed_only", False))
        settings["twitch_drops_paused"] = bool(getattr(self.config, "twitch_drops_paused", False))
        settings["twitch_manual"] = [dict(e) for e in self._twitch_manual()]
        settings["auto_add_games"] = list(getattr(self.config, "auto_add_games", []) or [])
        settings["twitch_bet"] = dict(getattr(self.config, "twitch_bet", {}) or {})
        return settings

    def _twitch_sync_miners(self):
        """Start a miner for every signed-in account (when Twitch points are on), stop the rest."""
        if getattr(self, "_shutting_down", False):
            return
        wanted = {a.get("login") for a in self._twitch_accounts() if a.get("login")}
        if not getattr(self.config, "twitch_points", True) and not getattr(self.config, "twitch_drops", True):
            wanted = set()
        for login in list(self._twitch_miners):
            miner = self._twitch_miners[login]
            if login not in wanted or miner.state == "stopped":
                miner.stop()
                self._twitch_miners.pop(login, None)
        for login in sorted(wanted - set(self._twitch_miners)):
            store = TokenStore(login)
            if not store.load().get("access_token"):
                continue
            miner = TwitchMiner(
                store, self._twitch_settings,
                on_log=lambda message, channel, login=login: self._log(message, "Twitch points", channel, platform="twitch"),
                on_points=self._twitch_points,
                on_subs=lambda subs, first: self.add_subscriptions(subs, notify_new=not first),
                on_status=self._emit_state,
                on_drops=self._twitch_drops_changed,
                on_claimed=self._twitch_drops_claimed,
                on_manual=lambda channel, seconds, login=login: self._twitch_manual_watched(login, channel, seconds),
                on_watch=lambda channel, text: self._notify("Started watching", f"Watching {channel} for {text}",
                                                            event="watch_started", platform="twitch"),
            )
            self._twitch_miners[login] = miner
            miner.start()

    # ---- drops -----------------------------------------------------------------------------

    def _twitch_drop_cache(self):
        """Twitch campaigns per account as last seen, kept on disk so Browse drops has them right after a start."""
        cache = self.__dict__.get("_twitch_drop_snapshots")
        if cache is None:
            cache = {}
            try:
                with open(os.path.join(DATA_DIR, TWITCH_DROPS_CACHE), encoding="utf-8") as handle:
                    saved = json.load(handle)
                if isinstance(saved, dict):
                    # what was being watched before a restart isn't watched now
                    cache = {k: dict(v, cached=True, target="", searching=False,
                                     campaigns=[dict(c, watching="") for c in v.get("campaigns") or [] if isinstance(c, dict)])
                             for k, v in saved.items() if isinstance(v, dict)}
            except (OSError, ValueError):
                pass
            self._twitch_drop_snapshots = cache
        return cache

    def _twitch_drops_changed(self, snapshot):
        cache = self._twitch_drop_cache()
        saved = cache.get(snapshot["login"]) or {}
        if not snapshot.get("synced") and saved:
            if not snapshot.get("error"):
                # nothing checked on Twitch yet since the start: keep the saved list, but say it's starting
                if bool(snapshot.get("searching")) != bool(saved.get("searching")):
                    saved["searching"] = bool(snapshot.get("searching"))
                    try:
                        self.emit({"type": "twitch_drops"})
                    except Exception:
                        pass
                return
            snapshot = dict(saved, error=snapshot["error"])  # keep the list, show why it didn't update
        # a new sync, or the drop channel changed: the pages hear it now, not with the next 5-second round
        keys = ("synced", "error", "target", "searching")
        checked = tuple(snapshot.get(k) for k in keys) != tuple(saved.get(k) for k in keys)
        cache[snapshot["login"]] = snapshot
        try:
            path = os.path.join(DATA_DIR, TWITCH_DROPS_CACHE)
            with open(path + ".tmp", "w", encoding="utf-8") as handle:
                json.dump(cache, handle)
            os.replace(path + ".tmp", path)
        except OSError as exc:
            debug_print(f"Couldn't save the Twitch drops list: {exc}")
        now = time.monotonic()
        if checked or now - self.__dict__.get("_twitch_drops_emitted", 0.0) >= 5:
            self._twitch_drops_emitted = now
            try:
                self.emit({"type": "twitch_drops"})
            except Exception:
                pass

    def _twitch_drops_claimed(self, entries, quiet):
        added = self._add_drop_entries(entries)
        if added and not quiet:
            for entry in entries:
                try:
                    self._notify("Drop claimed", f"{entry['reward']} ({entry.get('game') or 'Twitch'})", "drop_claimed",
                                 platform="twitch")
                except Exception:
                    pass

    def twitch_drops(self, payload=None):
        """Every signed-in account's Twitch campaigns with progress, for Browse drops and the Main menu.
        {"refresh": true} checks Twitch again now; a twitch_drops event follows when that's done."""
        miners = dict(getattr(self, "_twitch_miners", {}) or {})
        refreshing = bool((payload or {}).get("refresh")) and bool(miners)
        if refreshing:
            for miner in miners.values():
                miner.drops_changed()
        snapshots = dict(self._twitch_drop_cache())
        signed_in = {a.get("login") for a in self._twitch_accounts() if a.get("login")}
        return {"ok": True, "refreshing": refreshing,
                "accounts": [snapshots[l] for l in sorted(snapshots) if l in signed_in]}

    def _twitch_points(self, account, channel, balance, reason, event):
        self.add_points(account, channel, balance, reason, event)
        self._check_reward_alerts(account, channel, balance)

        now = time.monotonic()
        if now - self._twitch_points_emitted >= POINTS_EMIT_SECONDS:
            self._twitch_points_emitted = now
            try:
                self.emit({"type": "points"})
            except Exception:
                pass

    # ---- channel point rewards: what a channel sells, and "tell me when I have enough" --------------

    REWARDS_CACHE_SECONDS = 5 * 60

    def _reward_alerts(self):
        alerts = getattr(self.config, "twitch_reward_alerts", None)
        return [a for a in alerts if isinstance(a, dict)] if isinstance(alerts, list) else []

    def twitch_rewards(self, payload):
        """A channel's channel point rewards, with your balance there and the alerts you set."""
        account = str((payload or {}).get("account") or "")
        channel = str((payload or {}).get("channel") or "").strip().lower()
        if not channel:
            return {"ok": False, "error": "No channel given"}
        miners = dict(getattr(self, "_twitch_miners", {}) or {})
        miner = miners.get(account) or next(iter(miners.values()), None)
        if miner is None:
            return {"ok": False, "error": "Sign in to a Twitch account to see the rewards."}
        cache = self.__dict__.setdefault("_rewards_cache", {})
        key = (account, channel)
        found = cache.get(key)
        if not found or time.monotonic() - found[0] > self.REWARDS_CACHE_SECONDS or (payload or {}).get("refresh"):
            try:
                found = (time.monotonic(), miner.client.channel_rewards(channel))
            except Exception as exc:
                return {"ok": False, "error": f"Twitch didn't give the rewards: {exc}"}
            cache[key] = found
            # keep the alerts' names and prices up to date
            rewards = {r["id"]: r for r in found[1]["rewards"]}
            with self._lock:
                changed = False
                for a in self._reward_alerts():
                    r = rewards.get(a.get("reward_id"))
                    if a.get("account") == account and a.get("channel") == channel and r and (
                            a.get("cost") != r["cost"] or a.get("title") != r["title"]):
                        a["cost"], a["title"], changed = r["cost"], r["title"], True
                if changed:
                    self.config.save()
        data = found[1]
        alerts = [a.get("reward_id") for a in self._reward_alerts() if a.get("account") == account and a.get("channel") == channel]
        return {"ok": True, "account": account, "channel": channel, "enabled": data["enabled"],
                "points_name": data["name"], "balance": data["balance"], "rewards": data["rewards"], "alerts": alerts}

    def twitch_reward_alert(self, payload):
        """Switch "tell me when I have enough points for this reward" on or off."""
        p = payload or {}
        account, channel = str(p.get("account") or ""), str(p.get("channel") or "").strip().lower()
        reward_id = str(p.get("reward_id") or "")
        if not channel or not reward_id:
            return {"ok": False, "error": "No reward given"}
        balance = p.get("balance")
        with self._lock:
            alerts = [a for a in self._reward_alerts() if not (a.get("account") == account and a.get("channel") == channel
                                                                 and a.get("reward_id") == reward_id)]
            if p.get("on", True):
                cost = max(0, int(p.get("cost") or 0))
                # already enough: no message for that now, only once you dip under and come back
                notified = isinstance(balance, (int, float)) and balance >= cost
                alerts.append({"account": account, "channel": channel, "reward_id": reward_id,
                               "title": str(p.get("title") or "")[:120], "cost": cost, "notified": notified})
            self.config.twitch_reward_alerts = alerts
            self.config.save()
        return {"ok": True, "alerts": [a["reward_id"] for a in alerts if a.get("account") == account and a.get("channel") == channel]}

    def _check_reward_alerts(self, account, channel, balance):
        if balance is None:
            return
        reached = []
        with self._lock:
            changed = False
            for a in self._reward_alerts():
                if a.get("account") != account or a.get("channel") != channel:
                    continue
                enough = balance >= int(a.get("cost") or 0)
                if enough and not a.get("notified"):
                    a["notified"], changed = True, True
                    reached.append(a)
                elif not enough and a.get("notified"):
                    a["notified"], changed = False, True
            if changed:
                self.config.save()
        for a in reached:
            text = f"You have {balance:,} points on {channel}: enough for {a.get('title') or 'a reward'} ({int(a.get('cost') or 0):,})."
            self._log(f"🔔 {text}", "Twitch points", channel, platform="twitch")
            try:
                self._notify("Enough points", text, "points_goal", "twitch")
            except Exception:
                pass

    def _twitch_stop_all(self):
        for miner in list(getattr(self, "_twitch_miners", {}).values()):
            miner.stop()
        getattr(self, "_twitch_miners", {}).clear()
        for pending in list(getattr(self, "_twitch_pending", {}).values()):
            pending["cancel"].set()
