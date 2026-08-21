"""UI-independent backend service used by the WinUI frontend."""
from __future__ import annotations

import json
import os
import queue
import threading
import time
import uuid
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
from core.browser import accept_kick_cookies
from core.api import kick_live_status_by_api
from utils.helpers import (
    DATA_DIR,
    cookie_file_for_account,
    debug_print,
    domain_from_url,
    set_debug_config,
)

DROPS_CACHE_FILE = os.path.join(DATA_DIR, "winui_drops_cache.json")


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
        self._start_wait_timer = None
        self._status = "Ready"
        self._lock = threading.RLock()
        self._actions = queue.Queue()
        self._running = True
        threading.Thread(target=self._action_loop, daemon=True).start()
        threading.Thread(target=self._offline_retry_loop, daemon=True).start()
        threading.Thread(target=self._startup_progress_sync, daemon=True).start()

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
            "delete_finished": self.delete_finished,
            "start_queue": self.start_queue,
            "stop_queue": self.stop_queue,
            "skip_creator": self.skip_creator,
            "remove_account": self.remove_account,
            "rename_account": self.rename_account,
            "start_login": self.start_login,
            "finish_login": self.finish_login,
            "cancel_login": self.cancel_login,
            "update_settings": self.update_settings,
            "sync_progress": self.sync_progress,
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
            self.config.load()
            return {
                "ok": True,
                "status": self._status,
                "queue_running": self.queue_running,
                "queue_current_idx": self._find_item_index(self.queue_current_item_id),
                "accounts": [
                    {
                        **account,
                        "cookies_valid": self._cookies_valid(account.get("id")),
                    }
                    for account in self.config.accounts
                ],
                "items": [
                    self._serialize_item(idx, item)
                    for idx, item in enumerate(self.config.items)
                    if not item.get("claimed")
                ],
                "settings": {
                    "mute": self.config.mute,
                    "hide_player": self.config.hide_player,
                    "mini_player": self.config.mini_player,
                    "force_160p": self.config.force_160p,
                    "stream_quality": self.config.stream_quality,
                    "auto_start": self.config.auto_start,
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
            self.config.load()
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
            self.config.load()
            if idx is None or idx < 0 or idx >= len(self.config.items):
                return {"ok": False, "error": "Invalid item index"}
            item = self.config.items[idx]
            if not item.get("is_manual_link"):
                return {"ok": False, "error": "Only manual links can be edited"}
            if idx in self.workers:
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
            result = fetch_drops_campaigns_and_progress()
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
                return {"ok": False, "error": "Campaign has no stream channels"}
            self._log(f"Added drop: {campaign.get('name', 'Unknown campaign')}", campaign.get("name", ""), "")
            return {"ok": True, **self.state()}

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
            return {"ok": True, "added": added, "skipped": skipped, **self.state()}

    def remove(self, payload):
        item_id = payload.get("item_id")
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
            if self.queue_running or self.workers:
                return self.stop_queue()
            self.queue_running = True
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
            self._status = "Ready"
            self._log("Queue stopped", "Queue", "")
            return {"ok": True, **self.state()}

    def skip_creator(self, _payload=None):
        with self._lock:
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
            detected_name = self._detect_logged_in_kick_name(driver)
            account_name = detected_name or fallback_name
            if not account_name:
                return {"ok": False, "needs_name": True, "error": "Kick username could not be detected."}
            if account_id:
                CookieManager.save_cookies(driver, "kick.com", account_id)
                self.config.update_account_name(account_id, account_name)
            else:
                account_id = self.config.add_account(account_name)
                CookieManager.save_cookies(driver, "kick.com", account_id)
            self._login_drivers.pop(login_id, None)
            self._log(f"Cookies saved for {account_name}", "Accounts", account_name)
            return {"ok": True, "account_id": account_id, "account_name": account_name, **self.state()}
        except Exception as exc:
            return {"ok": False, "error": f"Could not save cookies: {exc}"}
        finally:
            if login_id not in self._login_drivers:
                try:
                    driver.quit()
                except Exception:
                    pass

    def cancel_login(self, payload):
        login_id = payload.get("login_id") or payload.get("account_id")
        driver = self._login_drivers.pop(login_id, None)
        if driver:
            try:
                driver.quit()
            except Exception:
                pass
        return {"ok": True}

    def update_settings(self, payload):
        with self._lock:
            for key in ("mute", "hide_player", "mini_player", "force_160p", "auto_start", "dark_mode"):
                if key in payload:
                    setattr(self.config, key, bool(payload[key]))
            for key in ("language", "chromedriver_path", "extension_path"):
                if key in payload:
                    setattr(self.config, key, payload[key])
            if "stream_quality" in payload:
                quality = str(payload.get("stream_quality") or "160")
                self.config.stream_quality = quality if quality in {"160", "320", "480", "720", "1080"} else "160"
                self.config.force_160p = self.config.stream_quality == "160"
            if "theme_mode" in payload:
                theme_mode = payload.get("theme_mode")
                self.config.theme_mode = theme_mode if theme_mode in {"auto", "light", "dark"} else "dark"
                self.config.dark_mode = self.config.theme_mode == "dark"
            self.config.save()
            for worker in list(self.workers.values()):
                worker.mute = self.config.mute
                worker.hide_player = self.config.hide_player
                worker.mini_player = self.config.mini_player
                worker.force_160p = self.config.force_160p
                worker.stream_quality = self.config.stream_quality
            return {"ok": True, **self.state()}

    def delete_finished(self, _payload=None):
        with self._lock:
            self.config.load()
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
        updated = self._sync_all_drop_progress(manual=True)
        return {"ok": True, "updated": updated, **self.state()}

    def shutdown(self, _payload=None):
        self.stop_queue()
        for driver in list(self._login_drivers.values()):
            try:
                driver.quit()
            except Exception:
                pass
        self._login_drivers.clear()
        self._running = False
        return {"ok": True}

    def _action_loop(self):
        while self._running:
            try:
                action, value = self._actions.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                if action == "run_from":
                    self._run_queue_from(int(value))
                elif action == "start_index":
                    self._start_index(int(value))
            except Exception as exc:
                self._log(f"Backend error: {exc}", "Backend", "")
                self._emit_state()

    def _run_queue_from(self, start_idx):
        with self._lock:
            if self.workers:
                return
            self.config.load()
            waiting_for_start = False
            next_start = None
            for idx in range(start_idx, len(self.config.items)):
                item = self.config.items[idx]
                if item.get("finished") or item.get("claimed"):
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
                    self._log_item(item, f"Drop has not started yet; starts {self._format_datetime(item.get('campaign_starts_at'))}")
                    continue
                self.queue_current_idx = idx
                self.queue_current_item_id = item.get("id")
                self._status = f"Starting {self._streamer_name_from_url(item.get('url', ''))}"
                self._emit_state()
                self._actions.put(("start_index", idx))
                return
            self.queue_current_idx = None
            self.queue_current_item_id = None
            if waiting_for_start:
                self.queue_running = True
                self._status = f"Waiting for drop start: {self._format_datetime(next_start)}"
                self._log(f"No started drops available; waiting until {self._format_datetime(next_start)}", "Queue", "")
                self._schedule_start_wait(next_start)
            else:
                self.queue_running = False
                self._status = "Ready"
                self._prune_claimed_items()
                self._log("Queue finished", "Queue", "")
            self._emit_state()

    def _start_index(self, idx):
        with self._lock:
            if idx < 0 or idx >= len(self.config.items):
                return
            if self.workers:
                return
            item = self.config.items[idx]

        if not self._drop_has_started(item):
            self._log_item(item, f"Drop has not started yet; starts {self._format_datetime(item.get('campaign_starts_at'))}")
            with self._lock:
                self.queue_current_idx = None
                self.queue_current_item_id = None
                start_at = self._parse_datetime(item.get("campaign_starts_at"))
                self._status = f"Waiting for drop start: {self._format_datetime(start_at)}"
                self._schedule_start_wait(start_at)
                self._emit_state()
            return

        current_live = kick_live_status_by_api(item["url"])
        if current_live is not True:
            self._log_item(item, f"{self._streamer_name_from_url(item['url'])} is offline")
            if self._switch_to_live_alternative(idx):
                time.sleep(8)
                self._actions.put(("start_index", idx))
                return
            if current_live is None:
                self._log_item(item, "Could not verify live status; trying the current creator in Chrome")
            else:
                self._log_item(item, f"No live streamer available for {self._drop_title_for_item(item)}; waiting to retry")
                with self._lock:
                    self._status = "Waiting for live streamer"
                    self._emit_state()
                return

        domain = domain_from_url(item["url"])
        if not domain:
            self._log_item(item, "Invalid URL")
            return
        if not self._ensure_cookies(item, domain):
            return

        with self._lock:
            saved_seconds = int(item.get("cumulative_time" if item.get("is_global_drop") else "watched_seconds", 0) or 0)
            target_seconds = int(item.get("minutes", 0) or 0) * 60
            remaining_minutes = item.get("minutes", 0) or 0
            if target_seconds:
                remaining_seconds = max(0, target_seconds - saved_seconds)
                if remaining_seconds <= 0:
                    item["finished"] = True
                    self.config.save()
                    self._log_item(item, f"Already complete at {self._format_duration(saved_seconds)} watched")
                    self._emit_state()
                    self._actions.put(("run_from", idx + 1))
                    return
                remaining_minutes = remaining_seconds / 60
                self._log_item(item, f"Resuming at {self._format_duration(saved_seconds)} watched; {self._format_duration(remaining_seconds)} left")
            else:
                self._log_item(item, f"Resuming manual watch at {self._format_duration(saved_seconds)} watched")

            item_id = item["id"]
            stop_event = threading.Event()
            worker = StreamWorker(
                item["url"],
                remaining_minutes,
                on_update=lambda seconds, live, key=item_id: self._on_worker_update(key, seconds, live),
                on_finish=lambda elapsed, completed, key=item_id: self._on_worker_finish(key, elapsed, completed),
                stop_event=stop_event,
                driver_path=self.config.chromedriver_path,
                extension_path=self.config.extension_path,
                hide_player=bool(self.config.hide_player),
                mute=bool(self.config.mute),
                mini_player=bool(self.config.mini_player),
                force_160p=bool(self.config.force_160p),
                stream_quality=self.config.stream_quality,
                required_category_id=item.get("required_category_id"),
                account_id=item.get("account_id") or self.config.default_account_id,
            )
            self.workers[item_id] = worker
            self.queue_current_idx = idx
            self.queue_current_item_id = item_id
            self._status = f"Watching {self._streamer_name_from_url(item['url'])}"
            self._log_item(item, f"Start watching stream: {self._streamer_name_from_url(item['url'])} for {self._drop_title_for_item(item)}")
            self._emit_state()
            worker.start()

    def _on_worker_update(self, item_id, seconds, live):
        should_sync = False
        with self._lock:
            idx = self._find_item_index(item_id)
            if idx is None:
                return
            item = self.config.items[idx]
            progress = self._progress_text_for_seconds(item, seconds)
            status = "LIVE" if live else "Paused"
            self._status = f"{self._streamer_name_from_url(item.get('url', ''))}: {progress} ({status})"
            self._maybe_log_progress(item_id, idx)
            should_sync = self._should_sync_progress(item_id, item)
            self.emit({
                "type": "progress",
                "state": self.state(),
            })
        if should_sync:
            self._sync_progress_timing(item_id)

    def _on_worker_finish(self, item_id, elapsed, completed):
        with self._lock:
            if item_id in self._ignored_finishes:
                self._ignored_finishes.discard(item_id)
                return
            idx = self._find_item_index(item_id)
            if idx is None:
                return
            if self._complete_manual_skip(idx):
                return
            worker = self.workers.get(item_id)
            ended_offline = bool(worker and getattr(worker, "ended_because_offline", False))
            ended_wrong_category = bool(worker and getattr(worker, "ended_because_wrong_category", False))
            self.workers.pop(item_id, None)
            item = self.config.items[idx]
            elapsed = int(elapsed or 0)
            completed_value = completed
            campaign_id = item.get("campaign_id")

            if item.get("is_global_drop") and campaign_id:
                for other in self.config.items:
                    if other.get("campaign_id") == campaign_id:
                        other["cumulative_time"] = int(other.get("cumulative_time", 0) or 0) + elapsed
                        other["watched_seconds"] = other["cumulative_time"]
                target_minutes = int(item.get("minutes", 0) or 0)
                completed_value = bool(target_minutes and item.get("cumulative_time", 0) // 60 >= target_minutes)
                if completed_value:
                    for other in self.config.items:
                        if other.get("campaign_id") == campaign_id:
                            other["finished"] = True
            elif elapsed > 0:
                item["watched_seconds"] = int(item.get("watched_seconds", 0) or 0) + elapsed

            if completed_value:
                item["finished"] = True
                item["tried_channels"] = []
                self.config.save()
                self._log_item(item, f"Finished watching {self._drop_title_for_item(item)} at {self._progress_text_for_seconds(item, 0)}")
                if campaign_id:
                    threading.Thread(target=self._sync_claimed, args=(campaign_id, item.get("account_id")), daemon=True).start()
            elif ended_offline or ended_wrong_category:
                reason = "wrong category" if ended_wrong_category else "streamer went offline"
                self._log_item(item, f"{reason.capitalize()} for {self._streamer_name_from_url(item['url'])}")
                if self._switch_to_live_alternative(idx):
                    time.sleep(8)
                    self._actions.put(("start_index", idx))
                    self._emit_state()
                    return
                self._log_item(item, f"No live alternative found for {self._drop_title_for_item(item)}; waiting to retry")
                self.config.save()
            else:
                self.config.save()

            self._emit_state()
            if self.queue_running and self.queue_current_item_id == item_id:
                self.queue_current_idx = None
                self.queue_current_item_id = None
                self._actions.put(("run_from", idx + 1))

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
        self._emit_state()
        return False

    def _switch_to_live_alternative(self, idx):
        item = self.config.items[idx]
        current_url = item.get("url", "")
        channels = item.get("campaign_channels", [])
        tried = item.get("tried_channels", [])
        if current_url and current_url not in tried:
            tried.append(current_url)
        all_urls = []
        for channel in channels:
            url = channel.get("url") if isinstance(channel, dict) else channel
            if url:
                all_urls.append(url)
        if current_url and current_url not in all_urls:
            all_urls.append(current_url)
        if all_urls and len(tried) >= len(all_urls):
            tried.clear()
        for channel in channels:
            alt_url = channel.get("url") if isinstance(channel, dict) else channel
            if alt_url and alt_url != current_url and alt_url not in tried and kick_live_status_by_api(alt_url) is True:
                item["url"] = alt_url
                tried.append(alt_url)
                item["tried_channels"] = tried
                self.config.save()
                self._log_item(item, f"Streamer went offline, moving to next: {self._streamer_name_from_url(alt_url)}", alt_url)
                return True
        item["tried_channels"] = tried
        self.config.save()
        return False

    def _available_channel_url(self, item):
        urls = []
        current_url = item.get("url")
        if current_url:
            urls.append(current_url)
        for channel in item.get("campaign_channels", []):
            url = channel.get("url") if isinstance(channel, dict) else channel
            if url and url not in urls:
                urls.append(url)

        unknown = []
        for url in urls:
            status = kick_live_status_by_api(url)
            if status is True:
                return url
            if status is None:
                unknown.append(url)
        return unknown[0] if unknown else None

    def _complete_manual_skip(self, idx):
        item = self.config.items[idx]
        item_id = item["id"]
        next_url = item.pop("_manual_next_url", None)
        skip_drop = bool(item.pop("_manual_skip_drop", False))
        if not next_url and not skip_drop:
            return False
        self.workers.pop(item_id, None)
        if next_url:
            item["url"] = next_url
            self.config.save()
            if self.queue_running:
                self._actions.put(("start_index", idx))
            self._emit_state()
            return True
        self.config.save()
        if self.queue_running:
            self.queue_current_idx = None
            self.queue_current_item_id = None
            self._actions.put(("run_from", idx + 1))
        self._emit_state()
        return True

    def _save_worker_progress(self, item_ref, reason=None):
        idx = self._resolve_item_index(item_ref)
        if idx is None:
            return 0
        item_id = self.config.items[idx]["id"]
        worker = self.workers.get(item_id)
        if not worker:
            return 0
        elapsed = int(getattr(worker, "elapsed_seconds", 0) or 0)
        if elapsed <= 0:
            return 0
        item = self.config.items[idx]
        if item.get("is_global_drop"):
            item["cumulative_time"] = int(item.get("cumulative_time", 0) or 0) + elapsed
            item["watched_seconds"] = item["cumulative_time"]
        else:
            item["watched_seconds"] = int(item.get("watched_seconds", 0) or 0) + elapsed
        self.config.save()
        suffix = f" ({reason})" if reason else ""
        self._log_item(item, f"Saved progress{suffix}: {self._progress_text_for_seconds(item, 0)}")
        return elapsed

    def _sync_claimed(self, campaign_id, account_id):
        driver = None
        try:
            claim_result = claim_available_drops(account_id=account_id, headless=True)
            clicked_claims = int(claim_result.get("claimed", 0) or 0)
            claim_driver = claim_result.get("driver")
            if claim_driver:
                claim_driver.quit()
            match = None
            for attempt in range(4):
                result = fetch_drops_progress(account_id=account_id, headless=True)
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
            try:
                with self._lock:
                    if not self.queue_running or self.workers:
                        continue
                    self.config.load()
                    items = list(enumerate(self.config.items))
                for idx, item in items:
                    if item.get("finished") or item.get("claimed"):
                        continue
                    if not self._drop_has_started(item):
                        continue
                    live_url = self._available_channel_url(item)
                    if live_url:
                        with self._lock:
                            current_idx = self._find_item_index(item.get("id"))
                            if current_idx is None:
                                continue
                            current_item = self.config.items[current_idx]
                            current_item["url"] = live_url
                            self.config.save()
                        self._log_item(current_item, f"Stream back online, retrying: {self._streamer_name_from_url(live_url)}", live_url)
                        self._actions.put(("start_index", current_idx))
                        break
                else:
                    with self._lock:
                        next_start = self._next_pending_start()
                        if next_start:
                            self._status = f"Waiting for drop start: {self._format_datetime(next_start)}"
                            self._schedule_start_wait(next_start)
                            self._emit_state()
            except Exception as exc:
                debug_print(f"DEBUG: Offline retry monitor error: {exc}")

    def _startup_progress_sync(self):
        time.sleep(1.5)
        try:
            self._sync_all_drop_progress(manual=False)
        except Exception as exc:
            debug_print(f"DEBUG: Startup progress sync failed: {exc}")

    def _sync_all_drop_progress(self, manual=False):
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
        else:
            self._log("Startup drop progress sync started", "Drops", "")

        for account_id in account_ids:
            driver = None
            try:
                result = fetch_drops_progress(account_id=account_id, headless=True)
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
        if now - last < 900:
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

            with self._lock:
                idx = self._find_item_index(item_id)
                if idx is None:
                    return
                item = self.config.items[idx]
                worker = self.workers.get(item_id)
                elapsed = int(getattr(worker, "elapsed_seconds", 0) or 0)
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

    def _serialize_item(self, idx, item):
        worker = self.workers.get(item.get("id"))
        elapsed = int(getattr(worker, "elapsed_seconds", 0) or 0)
        url = item.get("url", "")
        return {
            "index": idx,
            "id": item.get("id", ""),
            "drop": self._drop_title_for_item(item),
            "creator": self._streamer_name_from_url(url),
            "url": url,
            "account_id": item.get("account_id") or "",
            "account": self._account_name(item.get("account_id")),
            "target_seconds": int(item.get("minutes", 0) or 0) * 60,
            "watched_seconds": int(item.get("cumulative_time" if item.get("is_global_drop") else "watched_seconds", 0) or 0) + elapsed,
            "progress": self._progress_text_for_seconds(item, elapsed),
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
            ),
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
        if not selected_url:
            return False
        values = {
            "url": selected_url,
            "minutes": self._campaign_minutes(campaign),
            "campaign_id": campaign_id,
            "campaign_channels": channels,
            "required_category_id": self._campaign_category_id(campaign),
            "campaign_starts_at": self._campaign_start_value(campaign),
            "campaign_ends_at": self._campaign_end_value(campaign),
            "is_global_drop": True,
            "campaign_name": campaign.get("name"),
            "game": campaign.get("game"),
            "reward_names": self._campaign_reward_names(campaign),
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
        self.config.add(**values)
        return True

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
                if not self.queue_running or self.workers:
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

    def _account_name(self, account_id):
        if not account_id:
            return "No account"
        for account in self.config.accounts:
            if account.get("id") == account_id:
                return account.get("name", account_id)
        return account_id

    def _cookies_valid(self, account_id):
        return bool(account_id and os.path.exists(cookie_file_for_account("kick.com", account_id)))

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
