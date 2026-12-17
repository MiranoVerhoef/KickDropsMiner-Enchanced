"""Watching a stream for reward cases while no drop needs the account."""
from __future__ import annotations

from core.service.common import *  # noqa: F401,F403  (imports and constants shared by the backend)


class FarmMixin:
    """Part of WinUIBackend: watching a stream for reward cases while no drop needs the account."""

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
                worker = self._new_player(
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
