"""Kick drop campaigns: the drop list, its cache and adding campaigns to the queue."""
from __future__ import annotations

from core.service.common import *  # noqa: F401,F403  (imports and constants shared by the backend)


class CampaignsMixin:
    """Part of WinUIBackend: kick drop campaigns: the drop list, its cache and adding campaigns to the queue."""

    def cached_drops(self, _payload=None):
        return {"ok": True, "campaigns": self._load_cached_campaigns(), "cached": True}

    def fetch_drops(self, payload=None):
        driver = None
        # quiet: a background refresh (auto-add) that does not drive the Browse drops page.
        emit = (lambda _event: None) if (payload or {}).get("quiet") else self.emit
        try:
            emit({"type": "drops_begin", "message": "Loading Kick drops..."})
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
                emit({
                    "type": "drops_campaign",
                    "campaign": serialized,
                    "loaded": len(mapped),
                    "total": total,
                })
                if emit is self.emit:
                    time.sleep(0.035)
            self._save_cached_campaigns(mapped)
            self._fill_reward_minutes(campaigns)
            emit({"type": "drops_end", "loaded": len(mapped), "total": total})
            if not (payload or {}).get("quiet"):
                # A list the user loaded also feeds auto-add, without a second fetch.
                threading.Thread(target=self._auto_add_drops, args=(campaigns,), daemon=True).start()
            return {"ok": True, "campaigns": mapped}
        except Exception as exc:
            emit({"type": "drops_error", "message": str(exc)})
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

    def _fill_reward_minutes(self, campaigns):
        """Queued drops added before 2.6.0 get their rewards' minutes from fresh campaign data."""
        by_id = {c.get("id"): c for c in campaigns if c.get("id")}
        with self._lock:
            changed = False
            for item in self.config.items:
                campaign = by_id.get(item.get("campaign_id"))
                if not campaign:
                    continue
                rewards = item.get("reward_minutes") or []
                if not rewards or any("image" not in r for r in rewards if isinstance(r, dict)):
                    item["reward_minutes"] = self._campaign_reward_minutes(campaign)
                    changed = True
                if not item.get("game_image") and campaign.get("game_image"):
                    item["game_image"] = campaign.get("game_image")
                    changed = True
            if changed:
                self.config.save()
                self._emit_state()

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
            "game_image": campaign.get("game_image") or "",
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
        extra = {key: values.pop(key) for key in ("is_general_drop", "category_slug", "game_image")}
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
                image = (reward.get("image_url") or reward.get("image") or reward.get("icon_url")
                         or reward.get("reward_image") or "")
                rewards.append({"name": reward["name"], "minutes": minutes, "image": image})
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

    def _find_campaign_index(self, campaign_id):
        if not campaign_id:
            return None
        for idx, item in enumerate(self.config.items):
            if item.get("campaign_id") == campaign_id:
                return idx
        return None
