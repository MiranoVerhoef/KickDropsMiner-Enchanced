"""Planning ahead: adding new drops for chosen games, and warning when a drop cannot finish in time."""
from __future__ import annotations

from core.service.common import *  # noqa: F401,F403  (imports and constants shared by the backend)

PLANNER_FIRST_RUN_SECONDS = 90
PLANNER_INTERVAL_SECONDS = 15 * 60


class PlannerMixin:
    """Part of WinUIBackend: auto-add for chosen games and the "will it finish?" estimate."""

    # ---- will it finish? -------------------------------------------------------------

    def _finish_estimates(self, now=None):
        """{item id: {"wont_finish": bool, "note": str}} for queued drops that have an end date (lock held).

        Drops play one after another per lane (one per account with parallel accounts, else
        one for the whole app), in queue order. A drop that cannot finish before it ends is
        marked; "if moved up" says when it would finish when started right now.
        """
        now = now or datetime.now(timezone.utc)
        lane_clock = {}
        estimates = {}
        for item in self.config.items:
            if item.get("finished") or item.get("claimed") or item.get("expired") or self._drop_has_ended(item):
                continue
            target = int(item.get("minutes", 0) or 0) * 60
            if not target:
                continue  # a manual link without a target never ends by itself
            lane = self._lane(item)
            clock = lane_clock.get(lane, now)
            start = self._parse_datetime(item.get("campaign_starts_at"))
            begin = max(clock, start) if start else clock
            remaining = max(0, target - self._saved_seconds(item) - self._unsaved_elapsed(self.workers.get(item.get("id"))))
            finish = begin + timedelta(seconds=remaining)
            end = self._parse_datetime(item.get("campaign_ends_at"))
            if end:
                if finish > end:
                    alone = max(now, start) if start else now
                    in_time_alone = alone + timedelta(seconds=remaining) <= end
                    note = (f"Can't finish before it ends ({self._format_datetime(end)}) with the drops above it; "
                            "move it up to finish in time." if in_time_alone
                            else f"Can't finish before it ends ({self._format_datetime(end)}): "
                                 f"{self._format_duration(remaining)} still needed.")
                    estimates[item.get("id")] = {"wont_finish": True, "in_time_if_moved_up": in_time_alone, "note": note}
                else:
                    estimates[item.get("id")] = {"wont_finish": False, "in_time_if_moved_up": True,
                                                 "note": f"Finishes around {self._format_datetime(finish)}"}
            # The lane stays busy with this drop until it is done or has ended.
            lane_clock[lane] = min(finish, end) if end else finish
        return estimates

    def _check_wont_finish(self):
        """Notify once per drop that can no longer finish in time."""
        with self._lock:
            estimates = self._finish_estimates()
            warned = self.__dict__.setdefault("_wont_finish_warned", set())
            late = [(item, estimates[item.get("id")]) for item in self.config.items
                    if estimates.get(item.get("id"), {}).get("wont_finish") and item.get("id") not in warned]
            for item, estimate in late:
                warned.add(item.get("id"))
                self._log_item(item, estimate["note"])
        for item, estimate in late:
            self._notify("Drop can't finish in time", f"{self._drop_title_for_item(item)}: {estimate['note']}",
                         event="wont_finish")

    # ---- auto-add for chosen games ---------------------------------------------------

    def _auto_add_account(self):
        wanted = getattr(self.config, "auto_add_account", "") or ""
        ids = [a.get("id") for a in self.config.accounts]
        return wanted if wanted in ids else (ids[0] if ids else None)

    def _auto_add_drops(self, campaigns=None):
        """Queue new drops (active and upcoming) of the games chosen in Settings. Returns how many were added."""
        games = {str(g).strip().lower() for g in getattr(self.config, "auto_add_games", []) or [] if str(g).strip()}
        if not games:
            return 0
        with self._lock:
            account_id = self._auto_add_account()
        if not account_id:
            return 0
        if campaigns is None:
            result = self.fetch_drops({"quiet": True})
            if not result.get("ok"):
                return 0
            campaigns = [c.get("raw") or c for c in result.get("campaigns", [])]
        added = []
        with self._lock:
            seen = set(getattr(self.config, "auto_added_ids", []) or [])
            queued = {item.get("campaign_id") for item in self.config.items}
            for campaign in campaigns:
                campaign_id = campaign.get("id")
                game = str(campaign.get("game") or "").strip().lower()
                if not campaign_id or game not in games or campaign_id in seen or campaign_id in queued:
                    continue
                if self._campaign_has_ended(campaign):
                    continue
                if self._add_or_update_campaign(campaign, account_id):
                    added.append(campaign)
                seen.add(campaign_id)
            if added:
                self.config.auto_added_ids = list(seen)[-500:]
                self.config.save()
                names = ", ".join(c.get("name") or "drop" for c in added[:5])
                more = f" and {len(added) - 5} more" if len(added) > 5 else ""
                self._log(f"Added automatically: {names}{more}", "Drops", "")
                self._emit_state()
                if self.queue_running:
                    self._actions.put(("run_from", 0))
        if added:
            self._notify("Drops added", f"{names}{more} ({self._account_name(account_id)})", event="auto_added")
            self._sync_after_add()
        return len(added)

    def _planner_loop(self):
        """Every 15 minutes: add drops for chosen games and warn about drops that cannot finish."""
        time.sleep(PLANNER_FIRST_RUN_SECONDS)
        while self._running:
            for task in (self._auto_add_drops, self._check_wont_finish):
                try:
                    task()
                except Exception as exc:
                    debug_print(f"DEBUG: planner task failed: {exc}")
            for _ in range(PLANNER_INTERVAL_SECONDS):
                if not self._running:
                    return
                time.sleep(1)
