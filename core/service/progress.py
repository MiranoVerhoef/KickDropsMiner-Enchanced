"""Drop progress from Kick's API and claiming finished drops."""
from __future__ import annotations

from core.service.common import *  # noqa: F401,F403  (imports and constants shared by the backend)
from core.service.drop_history import claimed_rewards


class ProgressMixin:
    """Part of WinUIBackend: drop progress from Kick's API and claiming finished drops."""

    def sync_progress(self, _payload=None):
        with self._lock:
            has_account = bool(self.config.accounts)
        if not has_account:
            return {"ok": False, "error": "Add a Kick account first; progress is read from Kick with its login."}
        updated = self._sync_all_drop_progress(manual=True)
        return {"ok": True, "updated": updated, **self.state()}

    def _sync_claimed(self, campaign_id, account_id):
        driver = None
        try:
            claim_result = claim_available_drops(account_id=account_id, headless=False)
            clicked_claims = int(claim_result.get("claimed", 0) or 0)
            self._record_drops(account_id, claim_result.get("rewards") or [], by_miner=True)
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
                    self._notify("Drop claimed", f"{item.get('campaign_name') or self._drop_title_for_item(item)} ({self._account_name(item.get('account_id'))})", event="drop_claimed")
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
                self._record_drops(account_id, result.get("rewards") or [], by_miner=True)
                with self._lock:
                    idx = self._find_campaign_index(campaign_id)
                    item = self.config.items[idx] if idx is not None else None
                if clicked and item is not None:
                    self._log_item(item, f"Claimed {clicked} reward(s) while watching")
                    self._notify("Reward claimed", f"{item.get('campaign_name') or self._drop_title_for_item(item)} ({self._account_name(account_id)})", event="drop_claimed")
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
        self._fill_drop_history()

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
                self._record_drops(account_id, claimed_rewards(progress_data))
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
            if not driver and not getattr(worker, "light", False):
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
                self._record_kick_progress(item, actual_seconds, worker)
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

    NOT_COUNTING_SECONDS = 15 * 60

    def _record_kick_progress(self, item, kick_seconds, worker):
        """Remember what Kick reports while this drop plays (lock held).

        Gives "counted by Kick in the last hour" for the queue, and one alert when Kick's
        number stands still for 15 minutes of watching a live stream.
        """
        samples = self.__dict__.setdefault("_kick_samples", {}).setdefault(item.get("id"), [])
        now = time.time()
        samples.append((now, int(kick_seconds), int(getattr(worker, "elapsed_seconds", 0) or 0) if worker else 0))
        while samples and now - samples[0][0] > 65 * 60:
            samples.pop(0)
        first = next((s for s in samples if now - s[0] <= self.NOT_COUNTING_SECONDS + 60), None)
        alerted = self.__dict__.setdefault("_not_counting_alerted", set())
        if not first or now - first[0] < self.NOT_COUNTING_SECONDS:
            return
        stood_still = int(kick_seconds) <= first[1]
        watched = samples[-1][2] - first[2] >= self.NOT_COUNTING_SECONDS * 2 // 3
        if stood_still and watched and item.get("id") not in alerted and self._fall_back_to_chrome(item, worker):
            self.__dict__["_kick_samples"].pop(item.get("id"), None)  # Chrome gets its own 15 minutes
            return
        if stood_still and watched and item.get("id") not in alerted:
            alerted.add(item.get("id"))
            self._log_item(item, "Kick has not counted any watch time for 15 minutes")
            self._notify("Kick isn't counting",
                         f"{self._drop_title_for_item(item)}: no progress from Kick for 15 minutes of watching.",
                         event="player_problem")
        elif not stood_still:
            alerted.discard(item.get("id"))

    def _kick_counted_last_hour(self, item_id):
        """Minutes Kick added to this drop in the last hour while the app watched it (None = not known yet)."""
        samples = self.__dict__.get("_kick_samples", {}).get(item_id) or []
        recent = [s for s in samples if time.time() - s[0] <= 60 * 60]
        if len(recent) < 2:
            return None
        return max(0, recent[-1][1] - recent[0][1]) // 60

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
