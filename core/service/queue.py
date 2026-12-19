"""The drop queue: order, lanes, starting and stopping players, saved watch time."""
from __future__ import annotations

from core.service.common import *  # noqa: F401,F403  (imports and constants shared by the backend)


class QueueMixin:
    """Part of WinUIBackend: the drop queue: order, lanes, starting and stopping players, saved watch time."""

    def add_manual(self, payload):
        url = (payload.get("url") or "").strip()
        minutes = int(payload.get("minutes") or 0)
        account_id = payload.get("account_id")
        if not url:
            return {"ok": False, "error": "Missing url"}
        import re
        twitch = re.match(r"^(?:https?://)?(?:www\.|m\.)?twitch\.tv/([A-Za-z0-9_]{2,25})/?$", url, re.I)
        if twitch:
            return self.add_twitch_link(twitch.group(1), minutes, payload.get("twitch_account"))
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
        self._twitch_drops_running(True)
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
        self._twitch_drops_running(False)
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
        """Skip the Kick creator being watched and the Twitch drop channel(s)."""
        payload = payload or {}
        skipped = [] if payload.get("item_id") else self._twitch_skip()
        result = self._skip_kick_creator(payload)
        if not result.get("ok") and skipped:
            return {"ok": True, **self.state()}
        return result

    def _skip_kick_creator(self, payload):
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
                self._notify("Queue finished", "All drops in the queue are done.", event="queue_finished")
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
            worker = self._new_player(
                item["url"],
                remaining_minutes,
                item_id=item_id,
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
            self._notify_watch_started(item)
            self._emit_state()
            worker.start()

    def _new_player(self, url, minutes, item_id=None, account_id=None, **settings):
        """A player for one stream: the light player (no Chrome) when it can be used, else Chrome."""
        if self._light_mode_for(url, account_id, item_id):
            settings.pop("profile_dir", None)
            return LightStreamWorker(url, minutes, account_id=account_id, **settings)
        return StreamWorker(url, minutes, account_id=account_id, **settings)

    def _light_mode_for(self, url, account_id, item_id=None):
        """Light mode needs the setting, curl_cffi, a Kick URL and the account's saved Kick login.

        A drop whose light player Kick stopped counting stays on Chrome until the app restarts.
        """
        if not getattr(self.config, "light_mode", False) or not kick_viewer.available():
            return False
        if "kick.com" not in (domain_from_url(url) or ""):
            return False
        if item_id in self.__dict__.get("_chrome_only", set()):
            return False
        return bool(kick_viewer._account_session(account_id)[0])

    def _fall_back_to_chrome(self, item, worker):
        """Called when Kick stopped counting a light player (lock held): restart the drop with Chrome."""
        if not getattr(worker, "light", False) or getattr(worker, "switch_to_chrome", False):
            return False
        self.__dict__.setdefault("_chrome_only", set()).add(item.get("id"))
        self._log_item(item, "Kick isn't counting light mode for this drop; switching to the Chrome player")
        worker.switch_to_chrome = True
        threading.Thread(target=worker.stop, daemon=True).start()
        return True

    def _notify_watch_started(self, item):
        """'Watching xqc for Rustmas 2026', once per streamer change: a restart of the same stream stays quiet."""
        streamer = self._streamer_name_from_url(item.get("url", ""))
        notified = self.__dict__.setdefault("_watch_notified", {})
        if notified.get(item.get("id")) == streamer:
            return
        notified[item.get("id")] = streamer
        self._notify("Started watching", f"Watching {streamer} for {self._drop_title_for_item(item)}", event="watch_started")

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
            if worker is not None and getattr(worker, "switch_to_chrome", False) and not completed:
                # Kick stopped counting the light player: same drop again, now with Chrome.
                item = self.config.items[idx]
                self._commit_worker_elapsed(item, worker)
                self.workers.pop(item_id, None)
                self._last_checkpoint.pop(item_id, None)
                self.config.save()
                self._emit_state()
                if self.queue_running:
                    self._actions.put(("start_item", item_id))
                return
            ended_offline = bool(worker and getattr(worker, "ended_because_offline", False))
            ended_wrong_category = bool(worker and getattr(worker, "ended_because_wrong_category", False))
            ended_not_counting = bool(worker and getattr(worker, "ended_because_not_counting", False))
            item = self.config.items[idx]
            self._track_player_failure(item, worker, elapsed)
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

    PLAYER_FAILURES_BEFORE_ALERT = 2

    def _track_player_failure(self, item, worker, elapsed):
        """Alert once when the player stops on an error twice in a row (for example Chrome cannot start)."""
        failures = self.__dict__.setdefault("_player_failures", {})
        item_id = item.get("id")
        error = getattr(worker, "error", None) if worker else None
        if not error or elapsed:
            failures.pop(item_id, None)
            return
        failures[item_id] = failures.get(item_id, 0) + 1
        if failures[item_id] == self.PLAYER_FAILURES_BEFORE_ALERT:
            self._notify("Player can't start",
                         f"{self._drop_title_for_item(item)}: {error[:300]}", event="player_problem")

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

    def _prune_claimed_items(self):
        before = len(self.config.items)
        self.config.items = [item for item in self.config.items if not item.get("claimed")]
        if len(self.config.items) != before:
            self.config.save()
