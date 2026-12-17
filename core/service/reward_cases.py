"""Kick reward cases (daily, weekly, event): checks, claims and history."""
from __future__ import annotations

from core.service.common import *  # noqa: F401,F403  (imports and constants shared by the backend)


class RewardCasesMixin:
    """Part of WinUIBackend: kick reward cases (daily, weekly, event): checks, claims and history."""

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
                self._notify("Reward case claimed", f"{text} ({account_name})", event="case_claimed")
            if not result.get("rewards"):
                for title in result.get("claimed") or []:
                    self._log(f"Claimed reward case: {title} ({account_name})", "Reward cases", "")
                    self._notify("Reward case claimed", f"{title} ({account_name})", event="case_claimed")
        except Exception as exc:
            debug_print(f"DEBUG: Reward case check crashed: {exc}")
        finally:
            with self._lock:
                self._reward_running.discard(account_id)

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
