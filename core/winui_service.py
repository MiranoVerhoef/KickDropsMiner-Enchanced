"""UI-independent backend service used by the WinUI frontend."""
from __future__ import annotations

import json
import os
import queue
import shutil
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from urllib.parse import urlparse

from core import (
    Config,
    CookieManager,
    StreamWorker,
    make_chrome_driver,
    claim_available_drops,
    fetch_drops_campaigns_and_progress,
    fetch_drops_progress,
)
from core import kick_login
from core.browser import accept_kick_cookies, cleanup_temp_profiles
from core import notify
from core.api import (
    claimable_rewards,
    kick_live_status_by_api,
    claim_reward_cases,
    check_kick_login,
    fetch_kick_profile,
    fetch_kick_username,
    reward_challenge_remaining,
    reward_challenge_title,
    fetch_top_live_channels,
    fetch_category_live_channels,
    resolve_category_id,
    readable_prize,
    normalize_channel_url,
)
from utils.helpers import (
    DATA_DIR,
    chrome_profile_for_account,
    cookie_file_for_account,
    debug_print,
    domain_from_url,
    set_debug_config,
)

DROPS_CACHE_FILE = os.path.join(DATA_DIR, "winui_drops_cache.json")
REWARD_HISTORY_FILE = os.path.join(DATA_DIR, "reward_history.json")
REWARD_HISTORY_LIMIT = 500
CHECKPOINT_SECONDS = 60  # how often watched time is written to config.json
PROGRESS_SYNC_SECONDS = 300  # how often Kick's own progress is read while watching
CLAIM_RETRY_SECONDS = 600
REWARD_FIRST_CHECK_SECONDS = 30  # first reward-case check after start
REWARD_MIN_INTERVAL_SECONDS = 5 * 60
REWARD_MAX_INTERVAL_SECONDS = 60 * 60
OFFLINE_RETRY_SECONDS = 120  # skip a drop with no live creator for this long


class WinUIBackend:
    """Small command service that owns queue workers outside any UI toolkit."""

    def __init__(self, emit):
        self.emit = emit
        self.config = Config()
        set_debug_config(self.config)
        self.workers = {}
        self.queue_running = False
        self.queue_current_idx = None
        self.queue_current_item_id = None
        self._ignored_finishes = set()
        self._last_progress_log = {}
        self._last_progress_sync = {}
        self._login_drivers = {}
        self._login_users = {}  # what was typed as user name at a web sign-in, for the account name
        self._start_wait_timer = None
        self._status = "Ready"
        self._lock = threading.RLock()
        self._actions = queue.Queue()
        self._running = True
        self._shutting_down = False
        self._last_checkpoint = {}
        self._offline_until = {}
        self._cookie_status_cache = {}
        self._starting_lanes = {}  # lane -> item id being started
        self._claiming = set()
        self._last_claim_attempt = {}
        self._last_login_notice = {}
        self._reward_next_check = {}  # account id -> monotonic time of the next reward-case check
        self._reward_checked = set()  # accounts checked at least once since start
        self._account_checks = {}  # account id -> login status, streak and level from Kick's API
        self._reward_running = set()
        self._started_at = time.monotonic()
        self._reward_pending = {}  # account id -> True (cases left), False (all claimed); missing = unknown
        self._reward_closest = {}  # account id -> closest open case {name, progress, threshold, checked_at}
        self._reward_open = {}  # account id -> every open case, closest first
        self.farm_workers = {}  # account id -> StreamWorker watching for reward cases
        self._farm_urls = {}
        self._farm_starting = set()
        self._farm_paused = set()  # removed by the user until the queue restarts
        self._farm_retry_at = {}
        self._farm_avoid = {}  # account id -> {url: monotonic until}
        self._live_flags = {}  # row id -> last live state reported by its watcher
        self._reward_history = self._load_reward_history()  # opened reward cases, newest first
        try:
            cleanup_temp_profiles()
        except Exception:
            pass
        threading.Thread(target=self._action_loop, daemon=True).start()
        threading.Thread(target=self._offline_retry_loop, daemon=True).start()
        threading.Thread(target=self._startup_progress_sync, daemon=True).start()
        threading.Thread(target=self._auto_start_queue, daemon=True).start()
        threading.Thread(target=self._reward_case_loop, daemon=True).start()
        threading.Thread(target=self._account_check_loop, daemon=True).start()
        threading.Thread(target=self._farm_loop, daemon=True).start()

    def handle(self, command, payload=None):
        payload = payload or {}
        handlers = {
            "state": self.state,
            "cached_drops": self.cached_drops,
            "add_manual": self.add_manual,
            "edit_manual": self.edit_manual,
            "fetch_drops": self.fetch_drops,
            "add_campaign": self.add_campaign,
            "add_campaigns": self.add_campaigns,
            "remove": self.remove,
            "move_item": self.move_item,
            "test_notification": self.test_notification,
            "view_session": self.view_session,
            "delete_finished": self.delete_finished,
            "start_queue": self.start_queue,
            "stop_queue": self.stop_queue,
            "skip_creator": self.skip_creator,
            "remove_account": self.remove_account,
            "rename_account": self.rename_account,
            "start_login": self.start_login,
            "login_password": self.login_password,
            "login_code": self.login_code,
            "finish_login": self.finish_login,
            "cancel_login": self.cancel_login,
            "update_settings": self.update_settings,
            "sync_progress": self.sync_progress,
            "check_accounts": self.check_accounts,
            "reward_history": self.reward_history,
            "shutdown": self.shutdown,
        }
        handler = handlers.get(command)
        if not handler:
            return {"ok": False, "error": f"Unknown command: {command}"}
        return handler(payload)

    def cached_drops(self, _payload=None):
        return {"ok": True, "campaigns": self._load_cached_campaigns(), "cached": True}

    def state(self, _payload=None):
        with self._lock:
            return {
                "ok": True,
                "status": self._status,
                "queue_running": self.queue_running,
                "queue_current_idx": self._find_item_index(self.queue_current_item_id),
                "accounts": [
                    {
                        **account,
                        "cookies_valid": self._cookies_valid(account.get("id"))
                        and (getattr(self, "_account_checks", {}).get(account.get("id")) or {}).get("login") != "expired",
                        **self._account_check_fields(account.get("id")),
                    }
                    for account in self.config.accounts
                ],
                "items": [
                    self._serialize_item(idx, item)
                    for idx, item in enumerate(self.config.items)
                    if not item.get("claimed")
                ] + self._farm_rows(),
                "reward_cases": self._reward_case_rows(),
                "settings": {
                    "mute": self.config.mute,
                    "show_in_viewer": bool(getattr(self.config, "show_in_viewer", True)),
                    "hide_player": self.config.hide_player,
                    "mini_player": self.config.mini_player,
                    "force_160p": self.config.force_160p,
                    "stream_quality": self.config.stream_quality,
                    "auto_start": self.config.auto_start,
                    "parallel_accounts": self.config.parallel_accounts,
                    "notifications": self.config.notifications,
                    # Keys are never sent back to the screen; only whether they are set.
                    "discord_set": bool(getattr(self.config, "discord_webhook", "")),
                    "profile_account": getattr(self.config, "profile_account", ""),
                    "pushover_set": bool(getattr(self.config, "pushover_user", "") and getattr(self.config, "pushover_token", "")),
                    # Only the first three characters, to recognise which key is saved.
                    "discord_hint": notify.masked(getattr(self.config, "discord_webhook", "")),
                    "pushover_user_hint": notify.masked(getattr(self.config, "pushover_user", "")),
                    "pushover_token_hint": notify.masked(getattr(self.config, "pushover_token", "")),
                    "close_to_tray": self.config.close_to_tray,
                    "auto_claim_rewards": self.config.auto_claim_rewards,
                    "farm_reward_cases": self.config.farm_reward_cases,
                    "farm_channel": self.config.farm_channel,
                    "dark_mode": self.config.dark_mode,
                    "theme_mode": self.config.theme_mode,
                    "language": self.config.language,
                    "chromedriver_path": self.config.chromedriver_path,
                    "extension_path": self.config.extension_path,
                },
            }

    def add_manual(self, payload):
        url = (payload.get("url") or "").strip()
        minutes = int(payload.get("minutes") or 0)
        account_id = payload.get("account_id")
        if not url:
            return {"ok": False, "error": "Missing url"}
        if not url.lower().startswith(("http://", "https://")):
            url = "https://" + url
        if not domain_from_url(url):
            return {"ok": False, "error": "Invalid URL"}
        with self._lock:
            if not account_id and self.config.accounts:
                account_id = self.config.accounts[0].get("id")
            self.config.add(
                url,
                max(0, minutes),
                account_id=account_id,
                is_manual_link=True,
                drop_name="Manual link",
            )
            item = self.config.items[-1]
            self._log_item(item, f"Added manual link for {self._streamer_name_from_url(url)}")
        return {"ok": True, **self.state()}

    def edit_manual(self, payload):
        item_id = payload.get("item_id")
        idx = self._resolve_item_index(item_id) if item_id else int(payload.get("index", -1))
        url = (payload.get("url") or "").strip()
        minutes = int(payload.get("minutes") or 0)
        account_id = payload.get("account_id")
        if not url:
            return {"ok": False, "error": "Missing url"}
        if not url.lower().startswith(("http://", "https://")):
            url = "https://" + url
        if not domain_from_url(url):
            return {"ok": False, "error": "Invalid URL"}
        with self._lock:
            if idx is None or idx < 0 or idx >= len(self.config.items):
                return {"ok": False, "error": "Invalid item index"}
            item = self.config.items[idx]
            if not item.get("is_manual_link"):
                return {"ok": False, "error": "Only manual links can be edited"}
            if item.get("id") in self.workers:
                return {"ok": False, "error": "Stop the queue before editing the active link"}
            item["url"] = url
            item["minutes"] = max(0, minutes)
            item["account_id"] = account_id or None
            item["drop_name"] = "Manual link"
            item["is_manual_link"] = True
            item["tried_channels"] = []
            self.config.save()
            self._log_item(item, f"Edited manual link for {self._streamer_name_from_url(url)}")
        return {"ok": True, **self.state()}

    def fetch_drops(self, _payload=None):
        driver = None
        try:
            self.emit({"type": "drops_begin", "message": "Loading Kick drops..."})
            with self._lock:
                fetch_account_id = self.config.default_account_id or (self.config.accounts[0].get("id") if self.config.accounts else None)
            result = fetch_drops_campaigns_and_progress(account_id=fetch_account_id)
            campaigns = result.get("campaigns", [])
            progress_data = [p for p in result.get("progress", []) if isinstance(p, dict)]
            driver = result.get("driver")
            progress_by_id = {p.get("id"): p for p in progress_data if p.get("id")}
            mapped = []
            total = len(campaigns)
            for campaign in campaigns:
                campaign_id = campaign.get("id")
                progress = progress_by_id.get(campaign_id)
                if progress:
                    campaign["progress_data"] = progress
                    campaign["progress_status"] = progress.get("status", "not_started")
                    campaign["progress_units"] = progress.get("progress_units", 0)
                    rewards_by_id = {
                        reward.get("id"): reward
                        for reward in progress.get("rewards", [])
                        if isinstance(reward, dict) and reward.get("id")
                    }
                    for reward in campaign.get("rewards", []):
                        progress_reward = rewards_by_id.get(reward.get("id"))
                        if progress_reward:
                            reward["progress"] = progress_reward.get("progress", 0.0)
                            reward["claimed"] = progress_reward.get("claimed", False)
                            reward["progress_required_units"] = progress_reward.get("required_units", 0)
                else:
                    campaign["progress_status"] = "not_started"
                    campaign["progress_units"] = 0
                    for reward in campaign.get("rewards", []):
                        reward["progress"] = 0.0
                        reward["claimed"] = False

                serialized = self._serialize_campaign(campaign)
                mapped.append(serialized)
                self.emit({
                    "type": "drops_campaign",
                    "campaign": serialized,
                    "loaded": len(mapped),
                    "total": total,
                })
                time.sleep(0.035)
            self._save_cached_campaigns(mapped)
            self._fill_reward_minutes(campaigns)
            self.emit({"type": "drops_end", "loaded": len(mapped), "total": total})
            return {"ok": True, "campaigns": mapped}
        except Exception as exc:
            self.emit({"type": "drops_error", "message": str(exc)})
            return {"ok": False, "error": str(exc), "campaigns": []}
        finally:
            if driver:
                try:
                    driver.quit()
                except Exception:
                    pass

    def add_campaign(self, payload):
        campaign = payload.get("campaign")
        account_id = payload.get("account_id")
        if not isinstance(campaign, dict):
            return {"ok": False, "error": "Missing campaign"}
        if self._campaign_has_ended(campaign):
            return {"ok": False, "error": "This drop campaign has ended"}
        with self._lock:
            if not account_id and self.config.accounts:
                account_id = self.config.accounts[0].get("id")
            if not account_id:
                return {"ok": False, "error": "Add a Kick account before adding drops"}
            if not self._add_or_update_campaign(campaign, account_id):
                return {"ok": False, "error": "Campaign has no stream channels or category"}
            self._log(f"Added drop: {campaign.get('name', 'Unknown campaign')}", campaign.get("name", ""), "")
            state = {"ok": True, **self.state()}
        self._sync_after_add()
        return state

    def add_campaigns(self, payload):
        campaigns = payload.get("campaigns")
        account_id = payload.get("account_id")
        if not isinstance(campaigns, list):
            return {"ok": False, "error": "Missing campaigns"}
        with self._lock:
            if not account_id and self.config.accounts:
                account_id = self.config.accounts[0].get("id")
            if not account_id:
                return {"ok": False, "error": "Add a Kick account before adding drops"}

            added = 0
            skipped = 0
            for campaign in campaigns:
                if not isinstance(campaign, dict):
                    skipped += 1
                    continue
                if self._campaign_has_ended(campaign):
                    skipped += 1
                    continue
                if self._add_or_update_campaign(campaign, account_id):
                    added += 1
                else:
                    skipped += 1

            if added:
                self._log(f"Added {added} drop(s) as a series", "Drops", "")
            state = {"ok": True, "added": added, "skipped": skipped, **self.state()}
        if added:
            self._sync_after_add()
        return state

    def remove(self, payload):
        item_id = payload.get("item_id")
        if isinstance(item_id, str) and item_id.startswith("farm:"):
            account_id = item_id[len("farm:"):]
            with self._lock:
                self._farm_paused.add(account_id)
                self._stop_farm_workers({account_id}, "removed; starts again with the next queue start")
                self._emit_state()
                return {"ok": True, **self.state()}
        idx = self._resolve_item_index(item_id) if item_id else int(payload.get("index", -1))
        with self._lock:
            if idx is None or idx < 0 or idx >= len(self.config.items):
                return {"ok": False, "error": "Invalid item index"}
            item = self.config.items[idx]
            item_id = item["id"]
            if item_id in self.workers:
                self._save_worker_progress(item_id, "removed")
                self._ignored_finishes.add(item_id)
                self.workers[item_id].stop()
                self.workers.pop(item_id, None)
            self._log_item(item, f"Removed {self._drop_title_for_item(item)}")
            self.config.remove(idx)
            return {"ok": True, **self.state()}

    def start_queue(self, _payload=None):
        with self._lock:
            if self.queue_running:
                # Already running (for example started automatically): never toggle it off here.
                return {"ok": True, **self.state()}
            self.queue_running = True
            self._farm_paused.clear()
            self.queue_current_idx = None
            self.queue_current_item_id = None
            self._status = "Running"
            self._log("Queue started", "Queue", "")
            self._emit_state()
            self._actions.put(("run_from", 0))
            return {"ok": True, **self.state()}

    def stop_queue(self, _payload=None):
        with self._lock:
            self.queue_running = False
            self.queue_current_idx = None
            self.queue_current_item_id = None
            self._cancel_start_wait_timer()
            for item_id, worker in list(self.workers.items()):
                self._save_worker_progress(item_id, "queue stopped")
                self._ignored_finishes.add(item_id)
                try:
                    worker.stop()
                except Exception:
                    pass
                self.workers.pop(item_id, None)
            self._stop_farm_workers(wait=True)
            self._status = "Ready"
            self._log("Queue stopped", "Queue", "")
            return {"ok": True, **self.state()}

    def skip_creator(self, payload=None):
        payload = payload or {}
        farm_id = payload.get("item_id")
        with self._lock:
            if not farm_id and not self.workers and self.farm_workers:
                farm_id = f"farm:{next(iter(self.farm_workers))}"
        if isinstance(farm_id, str) and farm_id.startswith("farm:"):
            account_id = farm_id[len("farm:"):]
            with self._lock:
                url = self._farm_urls.get(account_id)
                if url:
                    self._farm_avoid.setdefault(account_id, {})[url] = time.monotonic() + 30 * 60
                    self._log(f"Skipped {self._streamer_name_from_url(url)} for reward cases", "Reward cases", self._streamer_name_from_url(url))
                self._stop_farm_workers({account_id})
                self._emit_state()
                return {"ok": True, **self.state()}
        with self._lock:
            idx = self._find_item_index(payload.get("item_id")) if payload.get("item_id") in self.workers else None
            if idx is None:
                idx = self._find_item_index(self.queue_current_item_id)
            if idx is None and self.workers:
                idx = self._find_item_index(next(iter(self.workers.keys())))
            if idx is None or idx < 0 or idx >= len(self.config.items):
                return {"ok": False, "error": "No active creator to skip"}
            item = self.config.items[idx]
            current_url = item.get("url", "")
            self._log_item(item, f"Skipped creator: {self._streamer_name_from_url(current_url)}", current_url)

            tried = item.get("tried_channels", [])
            if current_url and current_url not in tried:
                tried.append(current_url)
            next_url = None
            for channel in item.get("campaign_channels", []):
                alt_url = channel.get("url") if isinstance(channel, dict) else channel
                if alt_url and alt_url != current_url and alt_url not in tried:
                    next_url = alt_url
                    tried.append(alt_url)
                    break
            item["tried_channels"] = tried
            if next_url:
                item["_manual_next_url"] = next_url
                self._log_item(item, f"Moving to next creator: {self._streamer_name_from_url(next_url)}", next_url)
            else:
                item["_manual_skip_drop"] = True
                self._log_item(item, f"No more creators for {self._drop_title_for_item(item)}; moving to next drop")
            self.config.save()
            item_id = item["id"]
            worker = self.workers.get(item_id)
            if worker:
                self._save_worker_progress(item_id, "creator skipped")
                worker.stop()
            else:
                self._complete_manual_skip(idx)
            return {"ok": True, **self.state()}

    def remove_account(self, payload):
        account_id = payload.get("account_id")
        if not account_id:
            return {"ok": False, "error": "Missing account id"}
        with self._lock:
            for item_id, worker in list(self.workers.items()):
                idx = self._find_item_index(item_id)
                if idx is not None and self.config.items[idx].get("account_id") == account_id:
                    self._save_worker_progress(item_id, "account removed")
                    self._ignored_finishes.add(item_id)
                    worker.stop()
                    self.workers.pop(item_id, None)
            self.config.items = [
                item for item in self.config.items
                if item.get("account_id") != account_id
            ]
            self.config.remove_account(account_id)
            self._delete_account_files(account_id)
            self._log(f"Removed account: {account_id}", "Accounts", "")
            return {"ok": True, **self.state()}

    def rename_account(self, payload):
        account_id = payload.get("account_id")
        name = (payload.get("name") or "").strip()
        if not account_id or not name:
            return {"ok": False, "error": "Missing account id or name"}
        with self._lock:
            if not self.config.update_account_name(account_id, name):
                return {"ok": False, "error": "Account not found"}
            self._log(f"Renamed account to {name}", "Accounts", name)
            return {"ok": True, **self.state()}

    def start_login(self, payload):
        account_id = payload.get("account_id")
        login_id = account_id or f"new-{uuid.uuid4().hex}"
        try:
            driver = make_chrome_driver(
                headless=False,
                visible_width=520,
                visible_height=720,
                driver_path=self.config.chromedriver_path,
                extension_path=self.config.extension_path,
                temporary_profile=True,
            )
            try:
                driver.set_window_size(520, 720)
                driver.set_window_position(80, 80)
            except Exception:
                pass
            driver.get("https://kick.com")
            self._login_drivers[login_id] = driver
            threading.Thread(target=lambda: self._accept_cookies_later(driver), daemon=True).start()
            label = self._account_name(account_id) if account_id else "new account"
            self._log(f"Please sign in to Kick for {label}.", "Accounts", label)
            return {"ok": True, "login_id": login_id, "account_id": account_id}
        except Exception as exc:
            return {"ok": False, "error": f"Chrome start failed: {exc}"}

    def finish_login(self, payload):
        login_id = payload.get("login_id") or payload.get("account_id")
        account_id = payload.get("account_id")
        fallback_name = (payload.get("account_name") or "").strip()
        if not login_id:
            return {"ok": False, "error": "Missing login id"}
        driver = self._login_drivers.get(login_id)
        if driver is None:
            return {"ok": False, "error": "No login session is active"}
        try:
            # Kick's own API first, then the page; else the name typed at sign-in.
            token = kick_login._session_token(driver)
            detected_name = (fetch_kick_username(token=token) if token else None) or self._detect_logged_in_kick_name(driver)
            typed = (getattr(self, "_login_users", {}).get(login_id) or "").strip()
            typed_name = typed.split("@", 1)[0] if "@" in typed else typed
            account_name = detected_name or fallback_name or typed_name
            if not account_name:
                return {"ok": False, "needs_name": True, "error": "Kick username could not be detected."}
            if account_id:
                CookieManager.save_cookies(driver, "kick.com", account_id)
                if detected_name:
                    self.config.set_kick_username(account_id, detected_name)
                # A name chosen with Rename stays; only a re-login of an unnamed account sets it.
                if not self._account_name(account_id) or self._account_name(account_id) == account_id:
                    self.config.update_account_name(account_id, account_name)
                account_name = self._account_name(account_id)
            else:
                account_id = self.config.add_account(account_name, kick_username=detected_name)
                CookieManager.save_cookies(driver, "kick.com", account_id)
            self._login_drivers.pop(login_id, None)
            getattr(self, "_login_users", {}).pop(login_id, None)
            self._log(f"Cookies saved for {account_name}", "Accounts", account_name)
            threading.Thread(target=self._check_accounts, kwargs={"only": account_id}, daemon=True).start()
            return {"ok": True, "account_id": account_id, "account_name": account_name, **self.state()}
        except Exception as exc:
            return {"ok": False, "error": f"Could not save cookies: {exc}"}
        finally:
            if login_id not in self._login_drivers:
                try:
                    driver.quit()
                except Exception:
                    pass

    def login_password(self, payload):
        """Sign in by filling Kick's form with the given user name or email and password."""
        login_id = payload.get("login_id")
        driver = self._login_drivers.get(login_id)
        if driver is None:
            return {"ok": False, "error": "No login session is active"}
        user = str(payload.get("user") or "").strip()
        password = str(payload.get("password") or "")
        if not user or not password:
            return {"ok": False, "error": "Enter your Kick email or user name and password."}
        self.__dict__.setdefault("_login_users", {})[login_id] = user
        try:
            result = kick_login.submit_password(driver, user, password)
        except Exception as exc:
            result = {"step": "viewer", "message": f"Kick's sign-in form could not be filled in ({type(exc).__name__})."}
        return self._login_step(login_id, payload, result)

    def login_code(self, payload):
        """Enter the one-time code Kick sent during a login_password sign-in."""
        login_id = payload.get("login_id")
        driver = self._login_drivers.get(login_id)
        if driver is None:
            return {"ok": False, "error": "No login session is active"}
        try:
            result = kick_login.submit_code(driver, payload.get("code") or "")
        except Exception as exc:
            result = {"step": "viewer", "message": f"The code could not be entered ({type(exc).__name__})."}
        return self._login_step(login_id, payload, result)

    def _login_step(self, login_id, payload, result):
        if result.get("step") == "done":
            finished = self.finish_login({"login_id": login_id, "account_id": payload.get("account_id"),
                                          "account_name": payload.get("account_name")})
            return {**finished, "step": "done" if finished.get("ok") else "name"}
        return {"ok": True, "login_id": login_id, **result}

    def cancel_login(self, payload):
        login_id = payload.get("login_id") or payload.get("account_id")
        driver = self._login_drivers.pop(login_id, None)
        getattr(self, "_login_users", {}).pop(login_id, None)
        if driver:
            try:
                driver.quit()
            except Exception:
                pass
        return {"ok": True}

    def update_settings(self, payload):
        with self._lock:
            for key in ("mute", "hide_player", "mini_player", "force_160p", "auto_start", "dark_mode",
                        "parallel_accounts", "notifications", "close_to_tray", "auto_claim_rewards", "farm_reward_cases"):
                if key in payload:
                    setattr(self.config, key, bool(payload[key]))
            for key in ("language", "chromedriver_path", "extension_path"):
                if key in payload:
                    setattr(self.config, key, payload[key])
            if "farm_channel" in payload:
                self.config.farm_channel = normalize_channel_url(payload.get("farm_channel"))
            if "discord_webhook" in payload:
                webhook = str(payload.get("discord_webhook") or "").strip()
                if webhook and not notify.is_discord_webhook(webhook):
                    return {"ok": False, "error": "That is not a Discord webhook URL (https://discord.com/api/webhooks/...)."}
                self.config.discord_webhook = webhook
            if "profile_account" in payload:
                self.config.profile_account = str(payload.get("profile_account") or "")
            for key in ("pushover_user", "pushover_token"):
                if key in payload:
                    setattr(self.config, key, str(payload.get(key) or "").strip())
            if "stream_quality" in payload:
                quality = str(payload.get("stream_quality") or "160")
                self.config.stream_quality = quality if quality in {"160", "320", "480", "720", "1080"} else "160"
                self.config.force_160p = self.config.stream_quality == "160"
            if "theme_mode" in payload:
                theme_mode = payload.get("theme_mode")
                self.config.theme_mode = theme_mode if theme_mode in {"auto", "light", "dark"} else "dark"
                self.config.dark_mode = self.config.theme_mode == "dark"
            if "show_in_viewer" in payload:
                self.config.show_in_viewer = bool(payload["show_in_viewer"])
            self.config.save()
            if "show_in_viewer" in payload:
                self._place_in_viewer(reposition=True)
            for worker in list(self.workers.values()):
                worker.mute = self.config.mute
                worker.hide_player = self.config.hide_player
                worker.mini_player = self.config.mini_player
                worker.force_160p = self.config.force_160p
                worker.stream_quality = self.config.stream_quality
            return {"ok": True, **self.state()}

    def delete_finished(self, _payload=None):
        with self._lock:
            before = len(self.config.items)
            self.config.items = [
                item for item in self.config.items
                if not item.get("finished") and not item.get("claimed")
            ]
            removed = before - len(self.config.items)
            if removed:
                self.config.save()
                self._log(f"Deleted {removed} finished drop(s)", "Queue", "")
            else:
                self._log("No finished drops to delete", "Queue", "")
            self._emit_state()
            return {"ok": True, "removed": removed, **self.state()}

    def sync_progress(self, _payload=None):
        with self._lock:
            has_account = bool(self.config.accounts)
        if not has_account:
            return {"ok": False, "error": "Add a Kick account first; progress is read from Kick with its login."}
        updated = self._sync_all_drop_progress(manual=True)
        return {"ok": True, "updated": updated, **self.state()}

    def shutdown(self, _payload=None):
        """Save progress, close every Chrome window and stop background loops.

        Called on the 'shutdown' command and when the UI closes the bridge's stdin.
        """
        with self._lock:
            if self._shutting_down:
                return {"ok": True}
            self._shutting_down = True
        self.stop_queue()
        for driver in list(self._login_drivers.values()):
            try:
                driver.quit()
            except Exception:
                pass
        self._login_drivers.clear()
        self._running = False
        return {"ok": True}

    def move_item(self, payload):
        """Move a drop one place up or down in the queue; the queue watches drops in this order."""
        direction = payload.get("direction")
        with self._lock:
            idx = self._resolve_item_index(payload.get("item_id"))
            if idx is None or direction not in ("up", "down"):
                return {"ok": False, "error": "Unknown drop or direction"}
            # Claimed drops are not listed; step over them to the next listed drop.
            step = -1 if direction == "up" else 1
            other = idx + step
            while 0 <= other < len(self.config.items) and self.config.items[other].get("claimed"):
                other += step
            if not 0 <= other < len(self.config.items):
                return {"ok": True, **self.state()}
            items = self.config.items
            items[idx], items[other] = items[other], items[idx]
            self.config.save()
            if self.queue_running:
                # A drop moved above the one playing takes over its lane when it can run.
                self._actions.put(("run_from", 0))
            return {"ok": True, **self.state()}

    def _action_loop(self):
        while self._running:
            try:
                action, value = self._actions.get(timeout=0.5)
            except queue.Empty:
                continue
            if self._shutting_down:
                continue
            try:
                if action == "run_from":
                    self._run_queue_from(int(value), preempt=True)
                elif action == "run_after":
                    self._run_after(value)
                elif action == "start_item":
                    self._start_item(value)
                elif action == "start_index":
                    with self._lock:
                        item_id = self.config.items[int(value)].get("id") if 0 <= int(value) < len(self.config.items) else None
                    if item_id:
                        self._start_item(item_id)
                elif action == "recover":
                    self._recover_item(value)
            except Exception as exc:
                self._log(f"Backend error: {exc}", "Backend", "")
                self._emit_state()

    def _run_after(self, item_id):
        with self._lock:
            idx = self._find_item_index(item_id)
        self._run_queue_from(0 if idx is None else idx + 1)

    def _run_queue_from(self, start_idx, preempt=False):
        """Start the next runnable drop for every free lane, wrapping around the queue.

        With preempt (a reorder, a drop's start time, a queue start), a drop that
        can run takes the lane of a drop lower in the queue: that one's progress is
        saved and it continues later. After a drop ends the queue moves on without
        preempting, so a drop that just stopped cannot take its lane straight back.

        A lane is one Kick account when parallel accounts are on, otherwise the whole
        app: each lane watches at most one stream. Drops whose creators were all
        offline recently are skipped for a while; the queue keeps running while such
        drops remain.
        """
        with self._lock:
            if not self.queue_running:
                return
            count = len(self.config.items)
            start_idx = max(0, min(int(start_idx or 0), count))
            order = list(range(start_idx, count)) + list(range(0, start_idx))
            now = time.monotonic()
            busy = self._busy_lanes()
            waiting_for_start = False
            waiting_for_live = False
            next_start = None
            started = []
            lane_workers = {}  # lane -> (queue position, item id) of the drop watching in it
            if preempt:
                for worker_item_id in self.workers:
                    worker_idx = self._find_item_index(worker_item_id)
                    if worker_idx is not None:
                        lane_workers[self._lane(self.config.items[worker_idx])] = (worker_idx, worker_item_id)
            preempted = []
            for idx in order:
                item = self.config.items[idx]
                if item.get("finished") or item.get("claimed"):
                    continue
                if item.get("id") in self.workers:
                    continue
                if self._drop_has_ended(item):
                    item["expired"] = True
                    item["finished"] = True
                    self.config.save()
                    self._log_item(item, f"Drop expired at {self._format_datetime(item.get('campaign_ends_at'))}")
                    continue
                if not self._drop_has_started(item):
                    waiting_for_start = True
                    next_start = self._earlier_datetime(next_start, self._parse_datetime(item.get("campaign_starts_at")))
                    continue
                if self._offline_until.get(item.get("id"), 0) > now:
                    waiting_for_live = True
                    continue
                lane = self._lane(item)
                if lane in busy:
                    playing = lane_workers.get(lane)
                    if not (playing and playing[0] > idx and lane not in self._starting_lanes):
                        continue
                    preempted.append(playing[1])
                    lane_workers.pop(lane, None)
                busy.add(lane)
                self._starting_lanes[lane] = item.get("id")
                started.append((idx, item))

            for item_id in preempted:
                playing_idx = self._find_item_index(item_id)
                if playing_idx is not None:
                    self._log_item(self.config.items[playing_idx],
                                   f"Paused {self._drop_title_for_item(self.config.items[playing_idx])}: a drop higher in the queue can run")
                self._save_worker_progress(item_id, "a drop higher in the queue took over")
                self._ignored_finishes.add(item_id)
                worker = self.workers.pop(item_id, None)
                if worker is not None:
                    try:
                        worker.stop()
                    except Exception:
                        pass
                self._last_checkpoint.pop(item_id, None)

            if started:
                idx, item = started[0]
                self.queue_current_idx = idx
                self.queue_current_item_id = item.get("id")
                names = ", ".join(self._streamer_name_from_url(i.get("url", "")) or "top stream" for _, i in started)
                self._status = f"Starting {names}"
                self._emit_state()
                for _, item in started:
                    self._actions.put(("start_item", item.get("id")))
                if waiting_for_start:
                    self._schedule_start_wait(next_start)
                return

            if self.workers or self._starting_lanes:
                # Other lanes are still watching; nothing else to start right now.
                if waiting_for_start:
                    self._schedule_start_wait(next_start)
                return

            self.queue_current_idx = None
            self.queue_current_item_id = None
            if waiting_for_live:
                self._status = "Waiting for a live streamer"
                self._log("No live streamer right now; checking again every 30 seconds", "Queue", "")
                if waiting_for_start:
                    self._schedule_start_wait(next_start)
            elif waiting_for_start:
                self._status = f"Waiting for drop start: {self._format_datetime(next_start)}"
                self._log(f"No started drops available; waiting until {self._format_datetime(next_start)}", "Queue", "")
                self._schedule_start_wait(next_start)
            elif self._farm_enabled() and any(self._cookies_valid(a.get("id")) for a in self.config.accounts):
                # No drops to watch: keep running so reward cases get filled and claimed.
                self._status = self._farm_waiting_status()
            else:
                self.queue_running = False
                self._status = "Ready"
                self._prune_claimed_items()
                self._log("Queue finished", "Queue", "")
                self._notify("Queue finished", "All drops in the queue are done.")
            self._emit_state()

    def _lane(self, item):
        if not getattr(self.config, "parallel_accounts", False):
            return "_all"
        return item.get("account_id") or self.config.default_account_id or "_none"

    def _busy_lanes(self):
        lanes = set(self._starting_lanes)
        for worker_item_id in self.workers:
            idx = self._find_item_index(worker_item_id)
            lanes.add(self._lane(self.config.items[idx]) if idx is not None else "_all")
        return lanes

    def _lane_has_worker(self, lane, ignore_item_id=None):
        for worker_item_id in self.workers:
            if worker_item_id == ignore_item_id:
                continue
            idx = self._find_item_index(worker_item_id)
            if idx is None or self._lane(self.config.items[idx]) == lane:
                return True
        return False

    def _start_item(self, item_id):
        try:
            self._start_item_inner(item_id)
        finally:
            with self._lock:
                for lane, starting_id in list(self._starting_lanes.items()):
                    if starting_id == item_id:
                        del self._starting_lanes[lane]

    def _start_item_inner(self, item_id):
        with self._lock:
            if not self.queue_running or item_id in self.workers:
                return
            idx = self._find_item_index(item_id)
            if idx is None:
                return
            item = self.config.items[idx]
            if self._lane_has_worker(self._lane(item)):
                return
            if item.get("finished") or item.get("claimed"):
                self._actions.put(("run_after", item_id))
                return
            url = item.get("url", "")
            general = bool(item.get("is_general_drop"))

        if general and self._drop_has_started(item):
            url = self._refresh_general_channels(item_id)
            if not url:
                self._log_item(item, f"No live streams in {item.get('game') or 'the category'} right now")
                self._mark_waiting_for_live(item_id)
                return

        if not self._drop_has_started(item):
            self._log_item(item, f"Drop has not started yet; starts {self._format_datetime(item.get('campaign_starts_at'))}")
            with self._lock:
                if self.queue_current_item_id == item_id:
                    self.queue_current_idx = None
                    self.queue_current_item_id = None
            self._actions.put(("run_after", item_id))
            return

        # Network checks run without the lock so the UI stays responsive.
        current_live = kick_live_status_by_api(url)
        if current_live is False:
            self._log_item(item, f"{self._streamer_name_from_url(url)} is offline")
            if self._switch_to_live_alternative(item_id):
                self._actions.put(("start_item", item_id))
                return
            self._mark_waiting_for_live(item_id)
            return
        if current_live is None:
            self._log_item(item, "Could not verify live status; trying the current creator in Chrome")

        domain = domain_from_url(url)
        if not domain:
            self._log_item(item, "Invalid URL")
            self._mark_waiting_for_live(item_id)
            return
        with self._lock:
            if not self._ensure_cookies(item, domain):
                if self.queue_current_item_id == item_id:
                    self.queue_current_idx = None
                    self.queue_current_item_id = None
                self._offline_until[item_id] = time.monotonic() + OFFLINE_RETRY_SECONDS
                self._actions.put(("run_after", item_id))
                return

        with self._lock:
            if not self.queue_running or item_id in self.workers:
                return
            # The item may have been removed while we were checking.
            idx = self._find_item_index(item_id)
            if idx is None:
                return
            item = self.config.items[idx]
            if self._lane_has_worker(self._lane(item)):
                return
            saved_seconds = self._saved_seconds(item)
            target_seconds = int(item.get("minutes", 0) or 0) * 60
            remaining_minutes = item.get("minutes", 0) or 0
            if target_seconds:
                remaining_seconds = max(0, target_seconds - saved_seconds)
                if remaining_seconds <= 0:
                    item["finished"] = True
                    self.config.save()
                    self._log_item(item, f"Already complete at {self._format_duration(saved_seconds)} watched")
                    self._emit_state()
                    self._actions.put(("run_after", item_id))
                    return
                remaining_minutes = remaining_seconds / 60
                self._log_item(item, f"Resuming at {self._format_duration(saved_seconds)} watched; {self._format_duration(remaining_seconds)} left")
            else:
                self._log_item(item, f"Resuming manual watch at {self._format_duration(saved_seconds)} watched")

            account_id = item.get("account_id") or self.config.default_account_id
            self._yield_farm_lane(item)
            worker = StreamWorker(
                item["url"],
                remaining_minutes,
                on_update=lambda seconds, live, key=item_id: self._on_worker_update(key, seconds, live),
                on_finish=lambda elapsed, completed, key=item_id: self._on_worker_finish(key, elapsed, completed),
                stop_event=threading.Event(),
                driver_path=self.config.chromedriver_path,
                extension_path=self.config.extension_path,
                hide_player=bool(self.config.hide_player),
                mute=bool(self.config.mute),
                mini_player=bool(self.config.mini_player),
                force_160p=bool(self.config.force_160p),
                stream_quality=self.config.stream_quality,
                required_category_id=item.get("required_category_id"),
                campaign_id=item.get("campaign_id"),
                account_id=account_id,
                profile_dir=chrome_profile_for_account(account_id),
            )
            worker._kdm_saved_seconds = 0
            worker.on_log = lambda message, key=item_id: self._worker_log(key, message)
            self.workers[item_id] = worker
            self._place_in_viewer()
            self._offline_until.pop(item_id, None)
            self._last_checkpoint[item_id] = time.monotonic()
            self.queue_current_idx = idx
            self.queue_current_item_id = item_id
            self._status = f"Watching {self._streamer_name_from_url(item['url'])}"
            self._log_item(item, f"Start watching stream: {self._streamer_name_from_url(item['url'])} for {self._drop_title_for_item(item)}")
            self._emit_state()
            worker.start()

    def _mark_waiting_for_live(self, item_id):
        """No live creator for this drop: park it for a while and move on."""
        with self._lock:
            idx = self._find_item_index(item_id)
            if idx is not None:
                item = self.config.items[idx]
                self._log_item(item, f"No live streamer for {self._drop_title_for_item(item)}; trying other drops and retrying later")
            self._offline_until[item_id] = time.monotonic() + OFFLINE_RETRY_SECONDS
            if self.queue_current_item_id == item_id:
                self.queue_current_idx = None
                self.queue_current_item_id = None
        self._actions.put(("run_after", item_id))

    def _recover_item(self, item_id):
        """A watcher ended because the creator went offline or changed category."""
        if not self.queue_running:
            return
        if self._switch_to_live_alternative(item_id):
            self._actions.put(("start_item", item_id))
            return
        self._mark_waiting_for_live(item_id)

    def _on_worker_update(self, item_id, seconds, live):
        should_sync = False
        with self._lock:
            idx = self._find_item_index(item_id)
            if idx is None:
                return
            item = self.config.items[idx]
            worker = self.workers.get(item_id)
            self._live_flags[item_id] = bool(live)
            progress = self._progress_text_for_seconds(item, self._unsaved_elapsed(worker))
            status = "LIVE" if live else "Paused"
            if len(self.workers) > 1:
                names = []
                for other_id in self.workers:
                    other_idx = self._find_item_index(other_id)
                    if other_idx is not None:
                        names.append(self._streamer_name_from_url(self.config.items[other_idx].get("url", "")))
                self._status = f"Watching {len(self.workers)} streams: {', '.join(names)}"
            else:
                self._status = f"{self._streamer_name_from_url(item.get('url', ''))}: {progress} ({status})"
            # Checkpoint so a crash or a closed window loses at most a minute.
            now = time.monotonic()
            if worker and now - self._last_checkpoint.get(item_id, now) >= CHECKPOINT_SECONDS:
                self._last_checkpoint[item_id] = now
                if self._commit_worker_elapsed(item, worker):
                    self.config.save()
            self._maybe_log_progress(item_id, idx)
            should_sync = self._should_sync_progress(item_id, item)
            self.emit({
                "type": "progress",
                "state": self.state(),
            })
        if should_sync:
            self._sync_progress_timing(item_id)

    def _on_worker_finish(self, item_id, elapsed, completed):
        # Never sleep or do network calls here: this runs with the backend lock held
        # and would freeze every UI command. Recovery is queued instead.
        with self._lock:
            if item_id in self._ignored_finishes:
                self._ignored_finishes.discard(item_id)
                return
            idx = self._find_item_index(item_id)
            if idx is None:
                self.workers.pop(item_id, None)
                return
            if self._complete_manual_skip(idx):
                return
            worker = self.workers.get(item_id)
            ended_offline = bool(worker and getattr(worker, "ended_because_offline", False))
            ended_wrong_category = bool(worker and getattr(worker, "ended_because_wrong_category", False))
            ended_not_counting = bool(worker and getattr(worker, "ended_because_not_counting", False))
            item = self.config.items[idx]
            if worker:
                self._commit_worker_elapsed(item, worker)
            self.workers.pop(item_id, None)
            self._last_checkpoint.pop(item_id, None)
            completed_value = bool(completed)
            campaign_id = item.get("campaign_id")

            if item.get("is_global_drop") and campaign_id:
                target_minutes = int(item.get("minutes", 0) or 0)
                completed_value = bool(target_minutes and int(item.get("cumulative_time", 0) or 0) // 60 >= target_minutes)
                if completed_value:
                    for other in self.config.items:
                        if other.get("campaign_id") == campaign_id:
                            other["finished"] = True

            if completed_value:
                item["finished"] = True
                item["tried_channels"] = []
                self.config.save()
                self._log_item(item, f"Finished watching {self._drop_title_for_item(item)} at {self._progress_text_for_seconds(item, 0)}")
                if campaign_id:
                    threading.Thread(target=self._sync_claimed, args=(campaign_id, item.get("account_id")), daemon=True).start()
            elif ended_offline or ended_wrong_category or ended_not_counting:
                reason = ("Kick says this stream does not count for the drop" if ended_not_counting
                          else "wrong category" if ended_wrong_category else "streamer went offline")
                self._log_item(item, f"{reason.capitalize()} for {self._streamer_name_from_url(item['url'])}")
                self.config.save()
                self._emit_state()
                if self.queue_running:
                    self._actions.put(("recover", item_id))
                return
            else:
                self.config.save()

            self._emit_state()
            if self.queue_current_item_id == item_id:
                self.queue_current_idx = None
                self.queue_current_item_id = None
            if self.queue_running:
                self._actions.put(("run_after", item_id))

    def _ensure_cookies(self, item, domain):
        account_id = item.get("account_id") or self.config.default_account_id
        if not account_id:
            self._log_item(item, f"No Kick account connected for {self._drop_title_for_item(item)}")
            self._status = "Account required"
            self._emit_state()
            return False
        if os.path.exists(cookie_file_for_account(domain, account_id)) or os.path.exists(cookie_file_for_account(domain, None)):
            return True
        self._log_item(item, f"No valid cookies for {self._account_name(account_id)}; login required")
        self._status = "Login required"
        self._notify_login_needed(account_id)
        self._emit_state()
        return False

    def _switch_to_live_alternative(self, item_ref):
        """Point the item at another live creator. Returns True when one was found.

        Live checks run in parallel and without the backend lock.
        """
        with self._lock:
            idx = self._resolve_item_index(item_ref)
            if idx is None:
                return False
            item = self.config.items[idx]
            item_id = item.get("id")
            current_url = item.get("url", "")
            channels = []
            for channel in item.get("campaign_channels", []):
                url = channel.get("url") if isinstance(channel, dict) else channel
                if url and url not in channels:
                    channels.append(url)
            tried = list(item.get("tried_channels", []))
        if current_url and current_url not in tried:
            tried.append(current_url)
        all_urls = list(channels)
        if current_url and current_url not in all_urls:
            all_urls.append(current_url)
        if all_urls and len(set(tried)) >= len(all_urls):
            tried = [current_url] if current_url else []
        candidates = [url for url in channels if url != current_url and url not in tried]
        statuses = self._live_statuses(candidates)
        chosen = next((url for url in candidates if statuses.get(url) is True), None)
        if chosen is None and candidates and all(statuses.get(url) is None for url in candidates):
            # Kick's API is not answering: rotate through creators and let Chrome decide.
            chosen = candidates[0]

        with self._lock:
            idx = self._find_item_index(item_id)
            if idx is None:
                return False
            item = self.config.items[idx]
            if chosen:
                item["url"] = chosen
                tried.append(chosen)
                item["tried_channels"] = tried
                self.config.save()
                self._log_item(item, f"Moving to next creator: {self._streamer_name_from_url(chosen)}", chosen)
                return True
            item["tried_channels"] = tried
            self.config.save()
            return False

    def _refresh_general_channels(self, item_ref):
        """General drop (no channel list): point it at the most-watched live stream in its
        category, skipping creators already tried. Returns the chosen URL or None.

        Network calls run without the lock.
        """
        with self._lock:
            idx = self._resolve_item_index(item_ref)
            if idx is None:
                return None
            item = self.config.items[idx]
            item_id = item.get("id")
            category_id = item.get("required_category_id")
            slug = item.get("category_slug") or ""
            tried = list(item.get("tried_channels", []))
        if not category_id and slug:
            category_id = resolve_category_id(slug)
        streams = fetch_category_live_channels(category_id, limit=12) if category_id else []
        urls = [stream["url"] for stream in streams]
        if urls and all(url in tried for url in urls):
            tried = []
        chosen = next((url for url in urls if url not in tried), None)
        with self._lock:
            idx = self._find_item_index(item_id)
            if idx is None:
                return None
            item = self.config.items[idx]
            if category_id and not item.get("required_category_id"):
                item["required_category_id"] = category_id
            item["campaign_channels"] = [{"url": s["url"], "username": s["username"]} for s in streams]
            item["tried_channels"] = tried
            if chosen and chosen != item.get("url"):
                item["url"] = chosen
                top = streams[urls.index(chosen)]
                self._log_item(
                    item,
                    f"Most watched in {item.get('game') or 'the category'}: {top['username']} ({top['viewers']} viewers)",
                    chosen,
                )
            self.config.save()
        return chosen

    def _live_statuses(self, urls):
        urls = [url for i, url in enumerate(urls) if url and url not in urls[:i]]
        if not urls:
            return {}
        with ThreadPoolExecutor(max_workers=min(8, len(urls))) as pool:
            return dict(zip(urls, pool.map(kick_live_status_by_api, urls)))

    def _available_channel_url(self, item):
        if item.get("is_general_drop"):
            return self._refresh_general_channels(item.get("id"))
        urls = []
        current_url = item.get("url")
        if current_url:
            urls.append(current_url)
        for channel in item.get("campaign_channels", []):
            url = channel.get("url") if isinstance(channel, dict) else channel
            if url and url not in urls:
                urls.append(url)

        statuses = self._live_statuses(urls)
        for url in urls:
            if statuses.get(url) is True:
                return url
        unknown = [url for url in urls if statuses.get(url) is None]
        return unknown[0] if unknown else None

    def _complete_manual_skip(self, idx):
        item = self.config.items[idx]
        item_id = item["id"]
        next_url = item.pop("_manual_next_url", None)
        skip_drop = bool(item.pop("_manual_skip_drop", False))
        if not next_url and not skip_drop:
            return False
        self.workers.pop(item_id, None)
        self._last_checkpoint.pop(item_id, None)
        if next_url:
            item["url"] = next_url
            self.config.save()
            if self.queue_running:
                self._actions.put(("start_item", item_id))
            self._emit_state()
            return True
        self.config.save()
        if self.queue_running:
            self.queue_current_idx = None
            self.queue_current_item_id = None
            self._offline_until[item_id] = time.monotonic() + OFFLINE_RETRY_SECONDS
            self._actions.put(("run_after", item_id))
        self._emit_state()
        return True

    def _save_worker_progress(self, item_ref, reason=None):
        idx = self._resolve_item_index(item_ref)
        if idx is None:
            return 0
        item = self.config.items[idx]
        worker = self.workers.get(item["id"])
        if not worker:
            return 0
        saved = self._commit_worker_elapsed(item, worker)
        self.config.save()
        if saved and reason:
            self._log_item(item, f"Saved progress ({reason}): {self._progress_text_for_seconds(item, 0)}")
        return saved

    def _saved_seconds(self, item):
        key = "cumulative_time" if item.get("is_global_drop") else "watched_seconds"
        return int(item.get(key, 0) or 0)

    def _unsaved_elapsed(self, worker):
        """Seconds the worker watched that are not yet written into the item."""
        if not worker:
            return 0
        elapsed = int(getattr(worker, "elapsed_seconds", 0) or 0)
        saved = int(getattr(worker, "_kdm_saved_seconds", 0) or 0)
        return max(0, elapsed - saved)

    def _commit_worker_elapsed(self, item, worker):
        """Move the worker's unsaved seconds into the item (caller saves config)."""
        delta = self._unsaved_elapsed(worker)
        if delta <= 0:
            return 0
        worker._kdm_saved_seconds = int(getattr(worker, "_kdm_saved_seconds", 0) or 0) + delta
        campaign_id = item.get("campaign_id")
        if item.get("is_global_drop"):
            targets = [o for o in self.config.items if campaign_id and o.get("campaign_id") == campaign_id] or [item]
            for other in targets:
                other["cumulative_time"] = int(other.get("cumulative_time", 0) or 0) + delta
                other["watched_seconds"] = other["cumulative_time"]
        else:
            item["watched_seconds"] = int(item.get("watched_seconds", 0) or 0) + delta
        return delta

    def _sync_claimed(self, campaign_id, account_id):
        driver = None
        try:
            claim_result = claim_available_drops(account_id=account_id, headless=False)
            clicked_claims = int(claim_result.get("claimed", 0) or 0)
            claim_driver = claim_result.get("driver")
            if claim_driver:
                claim_driver.quit()
            match = None
            for attempt in range(4):
                result = fetch_drops_progress(account_id=account_id, headless=False)
                driver = result.get("driver")
                progress_data = result.get("progress", [])
                match = next((c for c in progress_data if isinstance(c, dict) and c.get("id") == campaign_id), None)
                if match:
                    status = str(match.get("status") or "").lower()
                    rewards = match.get("rewards", [])
                    all_claimed = bool(rewards) and all(bool(r.get("claimed")) for r in rewards if isinstance(r, dict))
                    if status == "claimed" or all_claimed or clicked_claims:
                        break
                if driver:
                    try:
                        driver.quit()
                    except Exception:
                        pass
                    driver = None
                time.sleep(2 + attempt)
            if not match:
                with self._lock:
                    idx = self._find_campaign_index(campaign_id)
                    if idx is not None:
                        self._log_item(self.config.items[idx], "Claim check did not find this drop in Kick progress; keeping it in queue for retry")
                return
            rewards = match.get("rewards", [])
            all_claimed = bool(rewards) and all(bool(r.get("claimed")) for r in rewards if isinstance(r, dict))
            claimed = str(match.get("status") or "").lower() == "claimed" or all_claimed or clicked_claims > 0
            with self._lock:
                idx = self._find_campaign_index(campaign_id)
                if idx is None:
                    return
                item = self.config.items[idx]
                if claimed:
                    item["claimed"] = True
                    item["finished"] = True
                    detail = f"{clicked_claims} claim button(s) clicked" if clicked_claims else "Kick reports claimed"
                    self._log_item(item, f"Drop {self._drop_title_for_item(item)} claimed ({detail})")
                    self._notify("Drop claimed", f"{item.get('campaign_name') or self._drop_title_for_item(item)} ({self._account_name(item.get('account_id'))})")
                    if not self.queue_running and not self.workers:
                        self.config.remove(idx)
                    else:
                        self.config.save()
                else:
                    item["progress_units"] = match.get("progress_units", 0)
                    self.config.save()
                    self._log_item(item, f"Drop {self._drop_title_for_item(item)} is on {self._progress_text_for_seconds(item, 0)}")
                self._emit_state()
        except Exception as exc:
            debug_print(f"DEBUG: Could not sync claimed drop state: {exc}")
        finally:
            if driver:
                try:
                    driver.quit()
                except Exception:
                    pass

    def _offline_retry_loop(self):
        while self._running:
            time.sleep(30)
            if self._shutting_down:
                return
            try:
                with self._lock:
                    if not self.queue_running:
                        continue
                    busy = self._busy_lanes()
                    items = [
                        dict(item) for item in self.config.items
                        if item.get("id") not in self.workers and self._lane(item) not in busy
                    ]
                    idle = not self.workers and not self._starting_lanes
                if not items:
                    continue
                claimed_lanes = set()
                started_any = False
                for item in items:
                    if item.get("finished") or item.get("claimed"):
                        continue
                    if not self._drop_has_started(item) or self._drop_has_ended(item):
                        continue
                    with self._lock:
                        lane = self._lane(item)
                    if lane in claimed_lanes:
                        continue
                    live_url = self._available_channel_url(item)
                    if not live_url:
                        continue
                    with self._lock:
                        if not self.queue_running or lane in self._busy_lanes():
                            continue
                        current_idx = self._find_item_index(item.get("id"))
                        if current_idx is None:
                            continue
                        current_item = self.config.items[current_idx]
                        current_item["url"] = live_url
                        self.config.save()
                        self._offline_until.pop(current_item.get("id"), None)
                        self._starting_lanes[lane] = current_item.get("id")
                    claimed_lanes.add(lane)
                    started_any = True
                    self._log_item(current_item, f"Stream back online, retrying: {self._streamer_name_from_url(live_url)}", live_url)
                    self._actions.put(("start_item", current_item.get("id")))
                if not started_any and idle:
                    with self._lock:
                        next_start = self._next_pending_start()
                        if next_start and not self.workers:
                            self._status = f"Waiting for drop start: {self._format_datetime(next_start)}"
                            self._schedule_start_wait(next_start)
                            self._emit_state()
            except Exception as exc:
                debug_print(f"DEBUG: Offline retry monitor error: {exc}")

    def _auto_start_queue(self):
        """Start the queue on launch when 'Auto-start queue' is on."""
        time.sleep(4)
        try:
            with self._lock:
                if not self.config.auto_start or self.queue_running or self._shutting_down:
                    return
                pending = any(not item.get("finished") and not item.get("claimed") for item in self.config.items)
                pending = pending or (self._farm_enabled() and bool(self.config.accounts))
            if pending:
                self._log("Auto-start: starting the queue", "Queue", "")
                self.start_queue()
        except Exception as exc:
            debug_print(f"DEBUG: Auto-start failed: {exc}")

    def _notify(self, title, message):
        """Show a notification in the app (when enabled in Settings) and send it to Discord and Pushover when set."""
        if getattr(self.config, "notifications", True):
            self.emit({"type": "notify", "title": title, "message": message})
        try:
            notify.send_all(self.config, title, message)
        except Exception as exc:
            debug_print(f"DEBUG: Sending notification failed: {exc}")

    VIEW_SESSION_SECONDS = 10 * 60

    def _worker_log(self, item_id, message):
        with self._lock:
            idx = self._find_item_index(item_id)
            item = self.config.items[idx] if idx is not None else None
        if item is not None:
            self._log_item(item, message)
        else:
            self._log(message, "Player", "")

    # Docker sets this: its players can stay on the virtual screen the viewer shows.
    viewer_layout = False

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
        results = notify.send_all(self.config, "Kick Drop Miner", "Test notification: this channel works.", wait=True)
        if not results:
            return {"ok": False, "error": "Set a Discord webhook or Pushover keys first."}
        failed = {name: error for name, error in results.items() if error}
        if failed:
            return {"ok": False, "error": "; ".join(f"{name}: {error}" for name, error in failed.items()),
                    "results": results}
        return {"ok": True, "message": "Sent to " + " and ".join(results), "results": results}

    # --- Reward cases (daily, weekly and event cases on kick.com) ---

    def _watching_accounts(self):
        """Accounts that have a running worker (their watch time counts towards reward cases)."""
        accounts = set()
        with self._lock:
            for worker_item_id in self.workers:
                idx = self._find_item_index(worker_item_id)
                if idx is not None:
                    item = self.config.items[idx]
                    accounts.add(item.get("account_id") or self.config.default_account_id)
            accounts.update(self.farm_workers)
        accounts.discard(None)
        return accounts

    def _reward_accounts_due(self, now):
        """Accounts whose reward cases should be checked now.

        Each account is checked once shortly after start, then only while it is
        watching, timed to when its closest case should be ready.
        """
        if not getattr(self.config, "auto_claim_rewards", True):
            return []
        if now - self._started_at < REWARD_FIRST_CHECK_SECONDS:
            return []
        watching = self._watching_accounts()
        with self._lock:
            account_ids = [account.get("id") for account in self.config.accounts if account.get("id")]
        due = []
        for account_id in account_ids:
            if account_id in self._reward_running:
                continue
            first = account_id not in self._reward_checked
            if not first and account_id not in watching and not self.queue_running:
                continue
            if not first and now < self._reward_next_check.get(account_id, 0):
                continue
            if not self._cookies_valid(account_id):
                continue
            due.append(account_id)
        return due

    @staticmethod
    def _reward_check_interval(challenges):
        """Seconds until the next check: when the closest case should be ready, within 5-60 minutes."""
        remaining = [
            reward_challenge_remaining(challenge)
            for challenge in challenges
            if challenge.get("status") == "in_progress"
        ]
        remaining = [minutes for minutes in remaining if minutes is not None]
        if not remaining:
            return REWARD_MAX_INTERVAL_SECONDS
        seconds = min(remaining) * 60 + 60  # Kick counts whole minutes; give it one more
        return max(REWARD_MIN_INTERVAL_SECONDS, min(REWARD_MAX_INTERVAL_SECONDS, seconds))

    def _check_reward_cases(self, account_id):
        try:
            result = claim_reward_cases(account_id=account_id)
            now = time.monotonic()
            self._reward_checked.add(account_id)
            if not result.get("ok"):
                debug_print(f"DEBUG: Reward case check failed for {account_id}: {result.get('error')}")
                self._reward_next_check[account_id] = now + REWARD_MIN_INTERVAL_SECONDS * 2
                return
            challenges = result.get("challenges") or []
            self._reward_next_check[account_id] = now + self._reward_check_interval(challenges)
            account_name = self._account_name(account_id)
            open_cases = [c for c in challenges if c.get("status") == "in_progress"]
            with self._lock:
                was = self._reward_pending.get(account_id)
                self._reward_pending[account_id] = bool(open_cases)
                closest = min(open_cases, key=lambda c: reward_challenge_remaining(c) or 0) if open_cases else None
                if closest:
                    condition = closest.get("condition") or {}
                    self._reward_closest[account_id] = {
                        "name": reward_challenge_title(closest),
                        "progress": condition.get("progress") or 0,
                        "threshold": condition.get("threshold") or 0,
                        "checked_at": now,
                    }
                else:
                    self._reward_closest.pop(account_id, None)
                ordered = sorted(open_cases, key=lambda c: reward_challenge_remaining(c) or 0)
                self._reward_open[account_id] = [
                    {
                        "name": reward_challenge_title(c),
                        "progress": (c.get("condition") or {}).get("progress") or 0,
                        "threshold": (c.get("condition") or {}).get("threshold") or 0,
                        "ends_at": ((c.get("active_period") or {}).get("ends_at")) or "",
                        "resets_at": ((c.get("window") or {}).get("ends_at")) or "",
                        "checked_at": now,
                    }
                    for c in ordered
                ]
            summary = ", ".join(
                f"{reward_challenge_title(c)} {int(reward_challenge_remaining(c) or 0)} min left" for c in open_cases
            ) or "all claimed"
            if open_cases or was is not False:
                self._log(f"Reward cases for {account_name}: {summary}", "Reward cases", "")
            self._record_rewards(account_id, result.get("opened") or [], claimed_now=False)
            new_prizes = self._record_rewards(account_id, result.get("rewards") or [], claimed_now=True)
            for entry in new_prizes:
                text = f"{entry['case']}: {self._prize_text(entry)}"
                self._log(f"Claimed reward case {text} ({account_name})", "Reward cases", "")
                self._notify("Reward case claimed", f"{text} ({account_name})")
            if not result.get("rewards"):
                for title in result.get("claimed") or []:
                    self._log(f"Claimed reward case: {title} ({account_name})", "Reward cases", "")
                    self._notify("Reward case claimed", f"{title} ({account_name})")
        except Exception as exc:
            debug_print(f"DEBUG: Reward case check crashed: {exc}")
        finally:
            with self._lock:
                self._reward_running.discard(account_id)

    # ---- reward case history -------------------------------------------------

    def _load_reward_history(self):
        try:
            if os.path.exists(REWARD_HISTORY_FILE):
                with open(REWARD_HISTORY_FILE, "r", encoding="utf-8") as file:
                    data = json.load(file)
                if isinstance(data, list):
                    return [readable_prize(entry) for entry in data if isinstance(entry, dict)][:REWARD_HISTORY_LIMIT]
        except Exception as exc:
            debug_print(f"DEBUG: Could not read reward history: {exc}")
        return []

    def _save_reward_history(self):
        try:
            os.makedirs(os.path.dirname(REWARD_HISTORY_FILE), exist_ok=True)
            temp_file = REWARD_HISTORY_FILE + ".tmp"
            with open(temp_file, "w", encoding="utf-8") as file:
                json.dump(self._reward_history, file, indent=1)
            os.replace(temp_file, REWARD_HISTORY_FILE)
        except Exception as exc:
            debug_print(f"DEBUG: Could not save reward history: {exc}")

    @staticmethod
    def _prize_text(entry):
        if entry.get("duplicate"):
            minutes = entry.get("watch_minutes") or 0
            return f"duplicate, +{minutes} min watch time" if minutes else "duplicate"
        detail = " ".join(part for part in (str(entry.get("rarity") or "").title(), entry.get("type") or "") if part)
        return f"{entry.get('item')} ({detail})" if detail else str(entry.get("item") or "Unknown item")

    def _record_rewards(self, account_id, prizes, claimed_now):
        """Add opened cases to the history once each. Returns the new entries."""
        added = []
        with self._lock:
            known = {entry.get("key") for entry in self._reward_history}
            for prize in prizes:
                if not isinstance(prize, dict) or not prize.get("challenge_id"):
                    continue
                key = f"{account_id}|{prize['challenge_id']}|{prize.get('window_start') or ''}"
                if key in known:
                    continue
                known.add(key)
                claimed_at = datetime.now(timezone.utc).isoformat() if claimed_now or not prize.get("window_start") else prize["window_start"]
                added.append({
                    **prize,
                    "key": key,
                    "account_id": account_id or "",
                    "account": self._account_name(account_id),
                    "claimed_at": claimed_at,
                })
            if not added:
                return []
            self._reward_history = sorted(
                added + self._reward_history, key=lambda entry: entry.get("claimed_at") or "", reverse=True
            )[:REWARD_HISTORY_LIMIT]
            self._save_reward_history()
            history = list(self._reward_history)
        try:
            self.emit({"type": "reward_history", "history": history})
        except Exception:
            pass
        return added

    def reward_history(self, _payload=None):
        with self._lock:
            return {"ok": True, "history": list(self._reward_history)}

    # --- Account checks through Kick's API: login still valid, streak and level ---

    ACCOUNT_CHECK_SECONDS = 3 * 60 * 60

    def _account_check_fields(self, account_id):
        check = getattr(self, "_account_checks", {}).get(account_id) or {}
        return {
            "login_status": check.get("login") or "unknown",
            "streak": check.get("streak"),
            "level": check.get("level"),
            "level_progress": check.get("level_progress"),
            "level_badge": check.get("level_badge") or "",
        }

    def check_accounts(self, _payload=None):
        """Check every account's login (and read streak and level) right away."""
        self._check_accounts()
        return {"ok": True, **self.state()}

    def _check_accounts(self, only=None):
        with self._lock:
            accounts = [(a.get("id"), a.get("name") or a.get("id")) for a in self.config.accounts if a.get("id")]
        changed = False
        for account_id, name in accounts:
            if only and account_id != only:
                continue
            login = check_kick_login(account_id)
            status = "ok" if login is True else "expired" if login is False else "unknown"
            entry = {"login": status, "checked": time.time()}
            if login is True:
                try:
                    entry.update(fetch_kick_profile(account_id))
                except Exception as exc:
                    debug_print(f"DEBUG: Reading streak and level failed: {exc}")
                if not self._kick_username(account_id):
                    username = fetch_kick_username(account_id)
                    if username:
                        with self._lock:
                            self.config.set_kick_username(account_id, username)
            with self._lock:
                before = (self._account_checks.get(account_id) or {}).get("login")
                self._account_checks[account_id] = entry
            changed = True
            if status == "expired" and before != "expired":
                self._log(f"Kick no longer accepts the login of {name}; sign in again on the Accounts page", "Accounts", name)
                self._notify("Kick login needed", f"Sign in again for {name}.")
            elif status == "ok" and before == "expired":
                self._log(f"Login of {name} works again", "Accounts", name)
        if changed:
            self._emit_state()

    def _account_check_loop(self):
        time.sleep(5)
        while self._running and not self._shutting_down:
            try:
                self._check_accounts()
            except Exception as exc:
                debug_print(f"DEBUG: Account check failed: {exc}")
            for _ in range(int(self.ACCOUNT_CHECK_SECONDS / 5)):
                if self._shutting_down or not self._running:
                    return
                time.sleep(5)

    def _reward_case_loop(self):
        while self._running and not self._shutting_down:
            time.sleep(15)
            if self._shutting_down:
                return
            try:
                for account_id in self._reward_accounts_due(time.monotonic()):
                    with self._lock:
                        self._reward_running.add(account_id)
                    # One account at a time: each check opens a short-lived Chrome window.
                    self._check_reward_cases(account_id)
            except Exception as exc:
                debug_print(f"DEBUG: Reward case loop error: {exc}")

    # --- Reward case farming: watch a stream when an account has no drop to watch ---

    def _farm_enabled(self):
        return bool(getattr(self.config, "auto_claim_rewards", True) and getattr(self.config, "farm_reward_cases", True))

    def _account_lane(self, account_id):
        return account_id if getattr(self.config, "parallel_accounts", False) else "_all"

    def _farm_wanted(self, account_id):
        """True when this account still has reward cases to fill and farming may run."""
        return (
            self.queue_running
            and self._farm_enabled()
            and account_id not in self._farm_paused
            and self._reward_pending.get(account_id) is True
        )

    def _farm_waiting_status(self):
        if any(self._reward_pending.get(a.get("id")) is None for a in self.config.accounts):
            return "Checking reward cases"
        return "All reward cases claimed; checking again later"

    def _stop_farm_workers(self, account_ids=None, reason=None, wait=False):
        """Detach farm workers (caller holds the lock) and stop them (in the background unless wait)."""
        stopped = []
        for account_id in list(self.farm_workers):
            if account_ids is not None and account_id not in account_ids:
                continue
            worker = self.farm_workers.pop(account_id)
            self._farm_urls.pop(account_id, None)
            stopped.append(worker)
            if reason:
                self._log(f"Stopped reward case stream for {self._account_name(account_id)}: {reason}", "Reward cases", "")
        if stopped and wait:
            for worker in stopped:
                try:
                    worker.stop()
                except Exception:
                    pass
        elif stopped:
            threading.Thread(target=lambda: [w.stop() for w in stopped], daemon=True).start()
        return stopped

    def _yield_farm_lane(self, item):
        """A drop is about to start: free its lane from reward case streams."""
        if not self.farm_workers:
            return
        if getattr(self.config, "parallel_accounts", False):
            account_id = item.get("account_id") or self.config.default_account_id
            self._stop_farm_workers({account_id}, "a drop takes over")
        else:
            self._stop_farm_workers(None, "a drop takes over")

    def _farm_candidates(self):
        """Accounts that should start a reward case stream now (caller holds the lock)."""
        busy = self._busy_lanes()
        parallel = getattr(self.config, "parallel_accounts", False)
        if not parallel and (busy or self.farm_workers or self._farm_starting):
            return []
        now = time.monotonic()
        candidates = []
        for account in self.config.accounts:
            account_id = account.get("id")
            if not account_id or account_id in self.farm_workers or account_id in self._farm_starting:
                continue
            if not self._farm_wanted(account_id) or self._account_lane(account_id) in busy:
                continue
            if self._farm_retry_at.get(account_id, 0) > now or not self._cookies_valid(account_id):
                continue
            candidates.append(account_id)
            if not parallel:
                break
        return candidates

    def _pick_farm_url(self, account_id):
        """The favourite channel while it is live, otherwise the most-watched live stream."""
        avoid = {url for url, until in self._farm_avoid.get(account_id, {}).items() if until > time.monotonic()}
        favourite = normalize_channel_url(getattr(self.config, "farm_channel", ""))
        if favourite and favourite not in avoid and kick_live_status_by_api(favourite) is True:
            return favourite
        with self._lock:
            in_use = set(self._farm_urls.values())
        for url in fetch_top_live_channels():
            if url not in avoid and url not in in_use:
                return url
        return None

    def _start_farm(self, account_id):
        try:
            url = self._pick_farm_url(account_id)
            with self._lock:
                if not url:
                    self._farm_retry_at[account_id] = time.monotonic() + OFFLINE_RETRY_SECONDS
                    self._log(f"No live stream found to fill reward cases for {self._account_name(account_id)}", "Reward cases", "")
                    return
                if account_id in self.farm_workers or not self._farm_wanted(account_id):
                    return
                if self._account_lane(account_id) in self._busy_lanes():
                    return
                holder = {}
                worker = StreamWorker(
                    url,
                    0,
                    on_update=lambda seconds, live, acc=account_id: self._on_farm_update(acc, holder.get("w"), live),
                    on_finish=lambda elapsed, completed, acc=account_id: self._on_farm_finish(acc, holder.get("w")),
                    stop_event=threading.Event(),
                    driver_path=self.config.chromedriver_path,
                    extension_path=self.config.extension_path,
                    hide_player=bool(self.config.hide_player),
                    mute=bool(self.config.mute),
                    mini_player=bool(self.config.mini_player),
                    force_160p=bool(self.config.force_160p),
                    stream_quality=self.config.stream_quality,
                    account_id=account_id,
                    # Own profile, so a drop can start for this account while this Chrome closes.
                    profile_dir=chrome_profile_for_account(f"{account_id}-cases"),
                )
                holder["w"] = worker
                worker.on_log = lambda message: self._log(message, "Reward cases", "")
                self.farm_workers[account_id] = worker
                self._place_in_viewer()
                self._farm_urls[account_id] = url
                self._status = f"Filling reward cases on {self._streamer_name_from_url(url)}"
                self._log(
                    f"Watching {self._streamer_name_from_url(url)} for reward cases ({self._account_name(account_id)})",
                    "Reward cases",
                    self._streamer_name_from_url(url),
                )
                self._emit_state()
                worker.start()
        except Exception as exc:
            debug_print(f"DEBUG: Could not start reward case stream: {exc}")
        finally:
            with self._lock:
                self._farm_starting.discard(account_id)

    def _on_farm_update(self, account_id, worker, live):
        with self._lock:
            if worker is None or self.farm_workers.get(account_id) is not worker:
                return
            self._live_flags[f"farm:{account_id}"] = bool(live)
            if not self.workers:
                url = self._farm_urls.get(account_id, "")
                state = "LIVE" if live else "Paused"
                count = len(self.farm_workers)
                self._status = (
                    f"Filling reward cases on {self._streamer_name_from_url(url)} ({state})"
                    if count == 1 else f"Filling reward cases on {count} streams"
                )
            self.emit({"type": "progress", "state": self.state()})

    def _on_farm_finish(self, account_id, worker):
        with self._lock:
            if worker is None or self.farm_workers.get(account_id) is not worker:
                return  # stopped on purpose
            url = self._farm_urls.pop(account_id, "")
            self.farm_workers.pop(account_id, None)
            if url:
                self._farm_avoid.setdefault(account_id, {})[url] = time.monotonic() + 10 * 60
                reason = "went offline" if getattr(worker, "ended_because_offline", False) else "stopped"
                self._log(f"{self._streamer_name_from_url(url)} {reason}; picking another stream for reward cases", "Reward cases", self._streamer_name_from_url(url))
            self._emit_state()

    def _farm_loop(self):
        while self._running and not self._shutting_down:
            time.sleep(10)
            if self._shutting_down:
                return
            try:
                with self._lock:
                    unwanted = {account_id for account_id in self.farm_workers if not self._farm_wanted(account_id)}
                    if unwanted:
                        for account_id in unwanted:
                            done = self._reward_pending.get(account_id) is False
                            self._stop_farm_workers({account_id}, "all reward cases claimed" if done else None)
                        self._emit_state()
                    candidates = self._farm_candidates()
                    for account_id in candidates:
                        self._farm_starting.add(account_id)
                    idle = (self.queue_running and not candidates and not self.workers and not self.farm_workers
                            and not self._starting_lanes and not self._farm_starting)
                    if idle and self._farm_enabled() and (
                            self._status.startswith("Filling reward cases")
                            or self._status in ("Running", "Checking reward cases", "All reward cases claimed; checking again later")):
                        status = self._farm_waiting_status()
                        if status != self._status:
                            self._status = status
                            self._emit_state()
                for account_id in candidates:
                    self._start_farm(account_id)
            except Exception as exc:
                debug_print(f"DEBUG: Reward case farm loop error: {exc}")

    def _farm_rows(self):
        """Pseudo queue rows for reward case streams (caller holds the lock)."""
        rows = []
        base = len(self.config.items)
        now = time.monotonic()
        for offset, (account_id, worker) in enumerate(self.farm_workers.items()):
            url = self._farm_urls.get(account_id, "")
            closest = self._reward_closest.get(account_id) or {}
            threshold = int(closest.get("threshold") or 0) * 60
            watched = int(closest.get("progress") or 0) * 60 + int(max(0, now - closest.get("checked_at", now)))
            if threshold:
                watched = min(watched, threshold)
            name = closest.get("name") or "Reward cases"
            rows.append({
                "index": base + offset,
                "id": f"farm:{account_id}",
                "drop": f"Reward cases | {name} | {self._account_name(account_id)}",
                "creator": self._streamer_name_from_url(url),
                "url": url,
                "account_id": account_id,
                "account": self._account_name(account_id),
                "target_seconds": threshold,
                "watched_seconds": watched,
                "progress": "",
                "status": "Watching",
                "live": bool(self._live_flags.get(f"farm:{account_id}")),
                "is_reward_case": True,
                "is_manual_link": False,
                "cases": self._reward_case_rows({account_id}),
            })
        return rows

    def _reward_case_rows(self, account_ids=None):
        """Open reward cases with estimated progress (caller holds the lock).

        Progress grows from the last check while the account is watching something.
        """
        now = time.monotonic()
        watching = set(self.farm_workers)
        for worker_item_id in self.workers:
            idx = self._find_item_index(worker_item_id)
            if idx is not None:
                watching.add(self.config.items[idx].get("account_id") or self.config.default_account_id)
        rows = []
        for account_id, cases in self._reward_open.items():
            if account_ids is not None and account_id not in account_ids:
                continue
            for case in cases:
                threshold = int(case.get("threshold") or 0) * 60
                watched = int(case.get("progress") or 0) * 60
                if account_id in watching:
                    watched += int(max(0, now - case.get("checked_at", now)))
                if threshold:
                    watched = min(watched, threshold)
                rows.append({
                    "account_id": account_id,
                    "account": self._account_name(account_id),
                    "name": case.get("name") or "Reward case",
                    "watched_seconds": watched,
                    "target_seconds": threshold,
                    "ends_at": case.get("ends_at") or "",
                    "resets_at": case.get("resets_at") or "",
                })
        return rows

    def _notify_login_needed(self, account_id):
        now = time.monotonic()
        if now - self._last_login_notice.get(account_id, -10_000) < 3600:
            return
        self._last_login_notice[account_id] = now
        self._notify("Kick login needed", f"Sign in again for {self._account_name(account_id)} on the Accounts page.")

    def _has_claimable_reward(self, progress):
        """True when Kick reports a finished reward that is not claimed yet."""
        return bool(claimable_rewards(progress))

    def _start_claim(self, campaign_id, account_id):
        """Claim finished rewards in the background (throwaway Chrome profile)."""
        key = (campaign_id, account_id)
        now = time.monotonic()
        with self._lock:
            if key in self._claiming or now - self._last_claim_attempt.get(key, -10_000) < CLAIM_RETRY_SECONDS:
                return
            self._claiming.add(key)
            self._last_claim_attempt[key] = now

        def run():
            try:
                result = claim_available_drops(account_id=account_id, headless=False)
                driver = result.get("driver")
                if driver:
                    try:
                        driver.quit()
                    except Exception:
                        pass
                clicked = int(result.get("claimed", 0) or 0)
                with self._lock:
                    idx = self._find_campaign_index(campaign_id)
                    item = self.config.items[idx] if idx is not None else None
                if clicked and item is not None:
                    self._log_item(item, f"Claimed {clicked} reward(s) while watching")
                    self._notify("Reward claimed", f"{item.get('campaign_name') or self._drop_title_for_item(item)} ({self._account_name(account_id)})")
            except Exception as exc:
                debug_print(f"DEBUG: Claim while watching failed: {exc}")
            finally:
                with self._lock:
                    self._claiming.discard(key)

        threading.Thread(target=run, daemon=True).start()

    def _startup_progress_sync(self):
        time.sleep(1.5)
        try:
            self._sync_all_drop_progress(manual=False)
        except Exception as exc:
            debug_print(f"DEBUG: Startup progress sync failed: {exc}")

    def _sync_all_drop_progress(self, manual=False, reason="startup"):
        with self._lock:
            items = [
                item
                for item in self.config.items
                if item.get("is_global_drop") and item.get("campaign_id") and not item.get("claimed")
            ]
            account_ids = sorted({item.get("account_id") or self.config.default_account_id for item in items})

        if not items:
            if manual:
                self._log("Manual drop check found no campaign drops to sync", "Drops", "")
            return 0

        total_updated = 0
        if manual:
            self._log("Manual drop progress check started", "Drops", "")
        elif reason == "added":
            self._log("Reading progress from Kick for the added drop", "Drops", "")
        else:
            self._log("Startup drop progress sync started", "Drops", "")

        for account_id in account_ids:
            driver = None
            try:
                result = fetch_drops_progress(account_id=account_id, headless=False)
                driver = result.get("driver")
                progress_data = [p for p in result.get("progress", []) if isinstance(p, dict)]
                progress_by_id = {p.get("id"): p for p in progress_data if p.get("id")}
                with self._lock:
                    for item in self.config.items:
                        if not item.get("is_global_drop") or item.get("claimed"):
                            continue
                        item_account_id = item.get("account_id") or self.config.default_account_id
                        if item_account_id != account_id:
                            continue
                        match = progress_by_id.get(item.get("campaign_id"))
                        if not match:
                            continue
                        target_seconds = int(item.get("minutes", 0) or 0) * 60
                        actual_seconds = self._progress_seconds_from_api(match, target_seconds)
                        if actual_seconds is None:
                            continue
                        if target_seconds:
                            actual_seconds = min(actual_seconds, target_seconds)
                        old_seconds = int(item.get("cumulative_time", 0) or 0)
                        if abs(actual_seconds - old_seconds) >= 1:
                            item["cumulative_time"] = actual_seconds
                            item["watched_seconds"] = actual_seconds
                            item["progress_units"] = actual_seconds // 60
                            total_updated += 1
                        if target_seconds and actual_seconds >= target_seconds:
                            item["finished"] = True
                        if str(match.get("status") or "").lower() in {"claimed", "completed", "complete"}:
                            item["finished"] = True
                    self.config.save()
                    self._emit_state()
            except Exception as exc:
                self._log(f"Drop progress sync failed: {exc}", "Drops", "")
            finally:
                if driver:
                    try:
                        driver.quit()
                    except Exception:
                        pass

        message = f"Drop progress sync complete: {total_updated} drop(s) updated"
        self._log(message, "Drops", "")
        return total_updated

    def _emit_state(self):
        self.emit({"type": "state", "state": self.state()})

    def _accept_cookies_later(self, driver):
        time.sleep(1.5)
        try:
            accept_kick_cookies(driver)
        except Exception:
            pass

    def _detect_logged_in_kick_name(self, driver):
        endpoints = (
            "https://kick.com/api/v2/user",
            "https://kick.com/api/v1/user",
            "https://web.kick.com/api/v1/user",
            "https://web.kick.com/api/v1/users/me",
        )
        script = """
        const cb = arguments[arguments.length - 1];
        const urls = arguments[0];
        (async () => {
          for (const url of urls) {
            try {
              const res = await fetch(url, {
                credentials: 'include',
                cache: 'no-store',
                headers: { 'Accept': 'application/json' }
              });
              if (!res.ok) continue;
              const text = await res.text();
              if (text) return cb(text);
            } catch (e) {}
          }
          cb('');
        })();
        """
        try:
            driver.set_script_timeout(15)
            text = driver.execute_async_script(script, list(endpoints))
            data = json.loads(text) if text else None
        except Exception:
            data = None
        candidates = []
        if isinstance(data, dict):
            candidates.append(data)
            for key in ("data", "user", "result"):
                if isinstance(data.get(key), dict):
                    candidates.append(data[key])
        for candidate in candidates:
            for key in ("username", "name", "slug", "display_name"):
                value = candidate.get(key)
                if isinstance(value, str) and value.strip():
                    return value.strip()
        return None

    def _log(self, message, drop=None, creator=None):
        record = {
            "time": time.strftime("%H:%M:%S"),
            "message": message,
            "drop": drop or "",
            "creator": creator or "",
        }
        self.emit({"type": "log", "log": record})

    def _log_item(self, item, message, creator_url=None):
        self._log(
            message,
            self._drop_title_for_item(item),
            self._streamer_name_from_url(creator_url or item.get("url", "")),
        )

    def _maybe_log_progress(self, item_id, idx):
        now = time.monotonic()
        last = self._last_progress_log.get(item_id, 0)
        if now - last < 300:
            return
        item = self.config.items[idx]
        self._last_progress_log[item_id] = now
        self._log_item(item, f"Drop {self._drop_title_for_item(item)} is on {self._progress_text_for_seconds(item, 0)}")

    def _should_sync_progress(self, item_id, item):
        if not item.get("is_global_drop") or not item.get("campaign_id"):
            return False
        now = time.monotonic()
        last = self._last_progress_sync.get(item_id)
        if last is None:
            self._last_progress_sync[item_id] = now
            return False
        if now - last < PROGRESS_SYNC_SECONDS:
            return False
        self._last_progress_sync[item_id] = now
        return True

    def _sync_progress_timing(self, item_id):
        with self._lock:
            idx = self._find_item_index(item_id)
            if idx is None:
                return
            item = self.config.items[idx]
            campaign_id = item.get("campaign_id")
            account_id = item.get("account_id")
            worker = self.workers.get(item_id)
            driver = getattr(worker, "driver", None) if worker else None
            if not campaign_id:
                return
            if not driver:
                self._log_item(item, "Timing check skipped: active browser session is not ready")
                return

        try:
            result = fetch_drops_progress(driver=driver, account_id=account_id)
            progress_data = result.get("progress", [])
            match = next((c for c in progress_data if isinstance(c, dict) and c.get("id") == campaign_id), None)
            if not match:
                return
            if self._has_claimable_reward(match):
                self._start_claim(campaign_id, account_id)

            with self._lock:
                idx = self._find_item_index(item_id)
                if idx is None:
                    return
                item = self.config.items[idx]
                worker = self.workers.get(item_id)
                elapsed = self._unsaved_elapsed(worker)
                target_seconds = int(item.get("minutes", 0) or 0) * 60
                actual_seconds = self._progress_seconds_from_api(match, target_seconds)
                if actual_seconds is None:
                    return
                if target_seconds:
                    actual_seconds = min(actual_seconds, target_seconds)
                displayed_seconds = int(item.get("cumulative_time", 0) or 0) + elapsed
                drift = actual_seconds - displayed_seconds
                if abs(drift) < 60:
                    return

                if worker:
                    worker.elapsed_seconds = 0
                    worker._kdm_saved_seconds = 0
                    worker.minutes_target = max(0, target_seconds - actual_seconds) / 60 if target_seconds else 0
                    elapsed = 0

                corrected_base = actual_seconds
                for other in self.config.items:
                    if other.get("campaign_id") == campaign_id:
                        other["cumulative_time"] = corrected_base
                        other["watched_seconds"] = corrected_base
                        other["progress_units"] = actual_seconds // 60

                if target_seconds and actual_seconds >= target_seconds:
                    for other in self.config.items:
                        if other.get("campaign_id") == campaign_id:
                            other["finished"] = True
                    if worker:
                        worker.completed = True
                        worker.stop_event.set()

                self.config.save()
                direction = "ahead" if drift < 0 else "behind"
                self._log_item(
                    item,
                    f"Timing corrected from Kick progress: local timer was {direction} by {self._format_duration(abs(drift))}; now {self._progress_text_for_seconds(item, elapsed)}",
                )
                self._emit_state()
        except Exception as exc:
            with self._lock:
                idx = self._find_item_index(item_id)
                if idx is not None:
                    self._log_item(self.config.items[idx], f"Timing check failed: {exc}")

    def _progress_seconds_from_api(self, progress, target_seconds=0):
        status = str(progress.get("status") or "").lower()
        rewards = progress.get("rewards", []) if isinstance(progress.get("rewards"), list) else []
        if target_seconds and (status in {"claimed", "completed", "complete"} or (rewards and all(bool(r.get("claimed")) for r in rewards if isinstance(r, dict)))):
            return int(target_seconds)

        values = []
        for key in ("progress_units", "current_units", "earned_units", "watched_units"):
            value = progress.get(key)
            if isinstance(value, (int, float)):
                values.append(float(value))
        for reward in rewards:
            if not isinstance(reward, dict):
                continue
            required = reward.get("required_units") or reward.get("target_units")
            progress_value = reward.get("progress")
            if isinstance(required, (int, float)) and isinstance(progress_value, (int, float)):
                if 0 <= progress_value <= 1:
                    values.append(float(required) * float(progress_value))
                elif 1 < progress_value <= 100:
                    values.append(float(required) * (float(progress_value) / 100.0))
            for key in ("progress_units", "current_units", "earned_units", "watched_units"):
                reward_value = reward.get(key)
                if isinstance(reward_value, (int, float)):
                    values.append(float(reward_value))
        if not values:
            return None
        # Kick drop units are minutes for these campaigns.
        return int(max(values) * 60)

    def _fill_reward_minutes(self, campaigns):
        """Queued drops added before 2.6.0 get their rewards' minutes from fresh campaign data."""
        by_id = {c.get("id"): c for c in campaigns if c.get("id")}
        with self._lock:
            changed = False
            for item in self.config.items:
                campaign = by_id.get(item.get("campaign_id"))
                if campaign and not item.get("reward_minutes"):
                    item["reward_minutes"] = self._campaign_reward_minutes(campaign)
                    changed = True
            if changed:
                self.config.save()
                self._emit_state()

    def _reward_lines(self, item, watched_seconds):
        """Per-reward progress for a drop with several rewards, or [] for one reward."""
        rewards = [r for r in item.get("reward_minutes") or [] if isinstance(r, dict) and r.get("name")]
        if len(rewards) < 2:
            return []
        lines = []
        for reward in rewards:
            minutes = int(reward.get("minutes") or 0)
            seconds = min(watched_seconds, minutes * 60) if minutes else 0
            lines.append({
                "name": reward["name"],
                "target_seconds": minutes * 60,
                "watched_seconds": seconds,
                "done": bool(minutes) and watched_seconds >= minutes * 60,
            })
        return lines

    def _serialize_item(self, idx, item):
        worker = self.workers.get(item.get("id"))
        elapsed = self._unsaved_elapsed(worker)
        url = item.get("url", "")
        watched = self._saved_seconds(item) + elapsed
        rewards = self._reward_lines(item, watched)
        return {
            # With several rewards the row shows the campaign as its title and one line per reward.
            "title": item.get("campaign_name") or "" if rewards else "",
            "subtitle": " · ".join(p for p in (item.get("game"), self._account_name(item.get("account_id")) if item.get("account_id") else "") if p) if rewards else "",
            "rewards": rewards,
            "index": idx,
            "id": item.get("id", ""),
            "drop": self._drop_title_for_item(item),
            "creator": self._streamer_name_from_url(url) if url else ("Top stream" if item.get("is_general_drop") else ""),
            "url": url,
            "account_id": item.get("account_id") or "",
            "account": self._account_name(item.get("account_id")),
            "target_seconds": int(item.get("minutes", 0) or 0) * 60,
            "watched_seconds": watched,
            "progress": self._progress_text_for_seconds(item, elapsed),
            "live": bool(worker) and bool(self._live_flags.get(item.get("id"))),
            "status": "Watching" if worker else ("Expired" if item.get("expired") or self._drop_has_ended(item) else ("Finished" if item.get("finished") else "Queued")),
            "is_manual_link": bool(item.get("is_manual_link")),
        }

    def _serialize_campaign(self, campaign):
        rewards = []
        reward_image = ""
        for reward in campaign.get("rewards", []):
            name = reward.get("name")
            if name:
                rewards.append(name)
            if not reward_image:
                reward_image = (
                    reward.get("image_url")
                    or reward.get("image")
                    or reward.get("icon_url")
                    or reward.get("reward_image")
                    or ""
                )
        channels = self._campaign_channel_payload(campaign)
        return {
            "id": campaign.get("id") or "",
            "name": campaign.get("name", "Unknown Campaign"),
            "game": campaign.get("game", "Unknown Game"),
            "game_image": campaign.get("game_image", ""),
            "reward_image": reward_image,
            "status": campaign.get("progress_status", campaign.get("status", "unknown")),
            "starts_at": self._campaign_start_value(campaign) or "",
            "ends_at": self._campaign_end_value(campaign) or "",
            "has_started": self._campaign_has_started(campaign),
            "is_expired": self._campaign_has_ended(campaign),
            "rewards": ", ".join(rewards[:4]),
            "channels": ", ".join(
                (channel.get("username") or self._streamer_name_from_url(channel.get("url", "")))
                for channel in channels[:6]
            ) or "Most watched stream in the category",
            "minutes": self._campaign_minutes(campaign),
            "time": f"{self._campaign_minutes(campaign)} Minutes",
            "raw": campaign,
        }

    def _load_cached_campaigns(self):
        try:
            if not os.path.exists(DROPS_CACHE_FILE):
                return []
            with open(DROPS_CACHE_FILE, "r", encoding="utf-8") as file:
                data = json.load(file)
            if isinstance(data, dict):
                campaigns = data.get("campaigns", [])
                return campaigns if isinstance(campaigns, list) else []
        except Exception:
            pass
        return []

    def _save_cached_campaigns(self, campaigns):
        try:
            os.makedirs(os.path.dirname(DROPS_CACHE_FILE), exist_ok=True)
            with open(DROPS_CACHE_FILE, "w", encoding="utf-8") as file:
                json.dump({"saved_at": time.time(), "campaigns": campaigns}, file)
        except Exception as exc:
            debug_print(f"DEBUG: Could not save WinUI drops cache: {exc}")

    def _add_or_update_campaign(self, campaign, account_id):
        campaign_id = campaign.get("id")
        existing_idx = self._find_campaign_index(campaign_id)
        channels = self._campaign_channel_payload(campaign)
        selected_url = channels[0]["url"] if channels else None
        category = campaign.get("category") if isinstance(campaign.get("category"), dict) else {}
        category_slug = category.get("slug") or campaign.get("game_slug") or ""
        general = not selected_url
        if general and not (self._campaign_category_id(campaign) or category_slug):
            return False
        if general and existing_idx is not None:
            # Keep the stream it is on; the queue picks the top stream when it starts.
            selected_url = self.config.items[existing_idx].get("url") or ""
        values = {
            "url": selected_url or "",
            "minutes": self._campaign_minutes(campaign),
            "campaign_id": campaign_id,
            "campaign_channels": channels,
            "is_general_drop": general,
            "category_slug": category_slug,
            "required_category_id": self._campaign_category_id(campaign),
            "campaign_starts_at": self._campaign_start_value(campaign),
            "campaign_ends_at": self._campaign_end_value(campaign),
            "is_global_drop": True,
            "campaign_name": campaign.get("name"),
            "game": campaign.get("game"),
            "reward_names": self._campaign_reward_names(campaign),
            "reward_minutes": self._campaign_reward_minutes(campaign),
            "progress_units": campaign.get("progress_units", 0),
            "claimed": campaign.get("progress_status") == "claimed",
            "account_id": account_id,
            "is_manual_link": False,
            "drop_name": None,
        }
        if existing_idx is not None:
            self.config.items[existing_idx].update(values)
            self.config.save()
            return True
        extra = {key: values.pop(key) for key in ("is_general_drop", "category_slug")}
        # Start from the progress Kick already reports instead of 0.
        target = int(values.get("minutes") or 0) * 60
        known = max(0, int(values.get("progress_units") or 0)) * 60
        if target:
            known = min(known, target)
        if known:
            extra.update(cumulative_time=known, watched_seconds=known)
        self.config.add(**values)
        self.config.items[-1].update(extra)
        self.config.save()
        return True

    def _sync_after_add(self):
        """Read the real progress from Kick for drops that were just added."""
        def run():
            try:
                self._sync_all_drop_progress(manual=False, reason="added")
            except Exception as exc:
                debug_print(f"DEBUG: Progress sync after adding failed: {exc}")
        threading.Thread(target=run, daemon=True).start()

    def _campaign_channel_payload(self, campaign):
        return [
            {
                "url": channel.get("url") if isinstance(channel, dict) else channel,
                "username": channel.get("username", "") if isinstance(channel, dict) else "",
            }
            for channel in campaign.get("channels", [])
            if (channel.get("url") if isinstance(channel, dict) else channel)
        ]

    def _campaign_minutes(self, campaign, default=120):
        requirements = []
        for reward in campaign.get("rewards", []):
            try:
                required = int(reward.get("required_units", 0) or 0)
            except (TypeError, ValueError):
                continue
            if required > 0:
                requirements.append(required)
        return max(requirements) if requirements else default

    def _campaign_category_id(self, campaign):
        category = campaign.get("category", {})
        if isinstance(category, dict) and category.get("id"):
            return category.get("id")
        progress_data = campaign.get("progress_data", {})
        if isinstance(progress_data, dict):
            progress_category = progress_data.get("category", {})
            if isinstance(progress_category, dict):
                return progress_category.get("id")
        return campaign.get("category_id")

    def _campaign_reward_minutes(self, campaign):
        """Each reward with the minutes Kick asks for it, in Kick's order."""
        rewards = []
        for reward in campaign.get("rewards", []):
            try:
                minutes = int(reward.get("required_units", 0) or 0)
            except (TypeError, ValueError):
                minutes = 0
            if reward.get("name"):
                rewards.append({"name": reward["name"], "minutes": minutes})
        return rewards

    def _campaign_reward_names(self, campaign):
        return [
            reward.get("name")
            for reward in campaign.get("rewards", [])
            if reward.get("name")
        ]

    def _campaign_start_value(self, campaign):
        return campaign.get("starts_at") or campaign.get("start_at") or campaign.get("started_at")

    def _campaign_end_value(self, campaign):
        return campaign.get("ends_at") or campaign.get("end_at") or campaign.get("ended_at")

    def _campaign_has_started(self, campaign):
        start_value = self._campaign_start_value(campaign)
        start_dt = self._parse_datetime(start_value)
        return start_dt is None or start_dt <= datetime.now(timezone.utc)

    def _campaign_has_ended(self, campaign):
        end_dt = self._parse_datetime(self._campaign_end_value(campaign))
        return end_dt is not None and end_dt <= datetime.now(timezone.utc)

    def _drop_has_started(self, item):
        if item.get("is_manual_link"):
            return True
        start_dt = self._parse_datetime(item.get("campaign_starts_at"))
        return start_dt is None or start_dt <= datetime.now(timezone.utc)

    def _drop_has_ended(self, item):
        if item.get("is_manual_link"):
            return False
        end_dt = self._parse_datetime(item.get("campaign_ends_at"))
        return end_dt is not None and end_dt <= datetime.now(timezone.utc)

    def _next_pending_start(self):
        next_start = None
        for item in self.config.items:
            if item.get("finished") or item.get("claimed") or item.get("is_manual_link"):
                continue
            if self._drop_has_ended(item):
                continue
            start_dt = self._parse_datetime(item.get("campaign_starts_at"))
            if start_dt and start_dt > datetime.now(timezone.utc):
                next_start = self._earlier_datetime(next_start, start_dt)
        return next_start

    def _earlier_datetime(self, current, candidate):
        if candidate is None:
            return current
        if current is None or candidate < current:
            return candidate
        return current

    def _schedule_start_wait(self, start_dt):
        self._cancel_start_wait_timer()
        if start_dt is None:
            return
        delay = max(1, (start_dt - datetime.now(timezone.utc)).total_seconds())
        delay = min(delay, 24 * 60 * 60)

        def wake_queue():
            with self._lock:
                if not self.queue_running:
                    return
            self._actions.put(("run_from", 0))

        timer = threading.Timer(delay, wake_queue)
        timer.daemon = True
        self._start_wait_timer = timer
        timer.start()

    def _cancel_start_wait_timer(self):
        timer = self._start_wait_timer
        self._start_wait_timer = None
        if timer:
            try:
                timer.cancel()
            except Exception:
                pass

    def _parse_datetime(self, value):
        if value in (None, ""):
            return None
        try:
            if isinstance(value, (int, float)):
                timestamp = float(value)
                if timestamp > 10_000_000_000:
                    timestamp /= 1000
                return datetime.fromtimestamp(timestamp, tz=timezone.utc)
            text = str(value).strip()
            if not text:
                return None
            if text.endswith("Z"):
                text = text[:-1] + "+00:00"
            parsed = datetime.fromisoformat(text)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.astimezone(timezone.utc)
        except Exception:
            return None

    def _progress_text_for_seconds(self, item, elapsed_seconds):
        base = item.get("cumulative_time", 0) if item.get("is_global_drop") else item.get("watched_seconds", 0)
        total = int(base or 0) + int(elapsed_seconds or 0)
        target_minutes = int(item.get("minutes", 0) or 0)
        if not target_minutes:
            return f"Manual | {self._format_duration(total)}"
        target = target_minutes * 60
        remaining = max(0, target - total)
        return f"{self._format_duration(total)} / {self._format_duration(target)} | {self._format_duration(remaining)} left"

    def _format_duration(self, seconds):
        seconds = max(0, int(seconds or 0))
        minutes, secs = divmod(seconds, 60)
        return f"{minutes}m {secs}s" if minutes else f"{secs}s"

    def _format_datetime(self, value):
        parsed = self._parse_datetime(value)
        if parsed is None:
            return "later"
        return parsed.astimezone().strftime("%Y-%m-%d %H:%M")

    def _drop_title_for_item(self, item):
        if item.get("campaign_name"):
            parts = [item["campaign_name"]]
            if item.get("game"):
                parts.append(item["game"])
            rewards = item.get("reward_names") or []
            if rewards:
                parts.append(", ".join(rewards[:3]))
            if item.get("account_id"):
                parts.append(self._account_name(item.get("account_id")))
            return " | ".join(parts)
        if item.get("drop_name"):
            return item.get("drop_name")
        if item.get("is_manual_link"):
            return "Manual link"
        return item.get("url", "")

    def _streamer_name_from_url(self, url):
        try:
            parsed = urlparse(url)
            return parsed.path.strip("/").split("/")[0] or url
        except Exception:
            return url

    def _kick_username(self, account_id):
        for account in self.config.accounts:
            if account.get("id") == account_id:
                return account.get("kick_username") or ""
        return ""

    def _account_name(self, account_id):
        if not account_id:
            return "No account"
        for account in self.config.accounts:
            if account.get("id") == account_id:
                return account.get("name", account_id)
        return account_id

    def _cookies_valid(self, account_id):
        """True when the account has an unexpired Kick session cookie (cached for a minute)."""
        if not account_id:
            return False
        path = cookie_file_for_account("kick.com", account_id)
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            return False
        now = time.time()
        cached = self._cookie_status_cache.get(path)
        if cached and cached[0] == mtime and now - cached[2] < 60:
            return cached[1]
        valid = False
        try:
            with open(path, "r", encoding="utf-8") as file:
                cookies = json.load(file)
            names = {}
            for cookie in cookies if isinstance(cookies, list) else []:
                if isinstance(cookie, dict) and cookie.get("name"):
                    names[cookie["name"]] = cookie
            session = names.get("session_token")
            if session is not None:
                expiry = session.get("expiry")
                valid = not isinstance(expiry, (int, float)) or expiry > now
            else:
                valid = any(
                    not isinstance(c.get("expiry"), (int, float)) or c["expiry"] > now
                    for c in names.values()
                )
        except Exception:
            valid = False
        self._cookie_status_cache[path] = (mtime, valid, now)
        return valid

    def _delete_account_files(self, account_id):
        """Remove the saved cookies and Chrome profile of a removed account."""
        try:
            account_cookie_dir = os.path.dirname(cookie_file_for_account("kick.com", account_id))
            shutil.rmtree(account_cookie_dir, ignore_errors=True)
        except Exception:
            pass
        try:
            shutil.rmtree(chrome_profile_for_account(account_id), ignore_errors=True)
        except Exception:
            pass

    def _find_item_index(self, item_id):
        if not item_id:
            return None
        for idx, item in enumerate(self.config.items):
            if item.get("id") == item_id:
                return idx
        return None

    def _resolve_item_index(self, item_ref):
        if isinstance(item_ref, int):
            return item_ref if 0 <= item_ref < len(self.config.items) else None
        return self._find_item_index(item_ref)

    def _find_campaign_index(self, campaign_id):
        if not campaign_id:
            return None
        for idx, item in enumerate(self.config.items):
            if item.get("campaign_id") == campaign_id:
                return idx
        return None

    def _prune_claimed_items(self):
        before = len(self.config.items)
        self.config.items = [item for item in self.config.items if not item.get("claimed")]
        if len(self.config.items) != before:
            self.config.save()
