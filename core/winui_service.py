"""UI-independent backend service used by the WinUI frontend and the Docker web page.

The backend is split into mixins under core/service/ (queue, accounts, campaigns, progress,
reward cases, farming, notifications); this module puts them together.
"""
from __future__ import annotations

from core.service.common import *  # noqa: F401,F403  (re-exported for older imports and tests)
from core.service.accounts import AccountsMixin
from core.service.queue import QueueMixin
from core.service.reward_cases import RewardCasesMixin
from core.service.farm import FarmMixin
from core.service.progress import ProgressMixin
from core.service.campaigns import CampaignsMixin
from core.service.notifications import NotificationsMixin
from core.service.planner import PlannerMixin
from core.service.transfer import TransferMixin
from core.service.drop_history import DropHistoryMixin
from core.service.points import PointsMixin
from core.service.twitch import TwitchMixin
from core.service.kick_subs import KickSubsMixin

TWITCH_SWITCHES = ("twitch_points", "twitch_bonus_chests", "twitch_follow_raids", "twitch_watch_streaks",
                   "twitch_chat", "twitch_predictions", "twitch_drops", "twitch_drops_all", "twitch_drops_followed_only")
from core.twitch.miner import drops_mode  # noqa: E402

TWITCH_DROP_MODES = {"off": (False, False, False), "followed": (True, False, True),
                     "auto": (True, False, False), "all": (True, True, False)}  # drops, all, followed only


class WinUIBackend(
    AccountsMixin, QueueMixin, RewardCasesMixin, FarmMixin, ProgressMixin, CampaignsMixin, NotificationsMixin,
    PlannerMixin, TransferMixin, DropHistoryMixin, PointsMixin, TwitchMixin, KickSubsMixin,
):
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
        self._load_drop_history()  # claimed drops, newest first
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
        threading.Thread(target=self._planner_loop, daemon=True).start()
        self._twitch_init()
        self._kick_subs_init()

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
            "push_info": self.push_info,
            "push_subscribe": self.push_subscribe,
            "push_unsubscribe": self.push_unsubscribe,
            "push_test": self.push_test,
            "export_data": self.export_data,
            "import_data": self.import_data,
            "add_auto_games_now": self.add_auto_games_now,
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
            "drop_history": self.drop_history,
            "points_overview": self.points_overview,
            "points_channel": self.points_channel,
            "points_predictions": self.points_predictions,
            "subscriptions": self.subscriptions,
            "twitch_import": self.twitch_import,
            "twitch_login_start": self.twitch_login_start,
            "twitch_drops": self.twitch_drops,
            "twitch_login_cancel": self.twitch_login_cancel,
            "twitch_remove_account": self.twitch_remove_account,
            "twitch_rename_account": self.twitch_rename_account,
            "twitch_rewards": self.twitch_rewards,
            "twitch_reward_alert": self.twitch_reward_alert,
            "remove_twitch_link": self.remove_twitch_link,
            "shutdown": self.shutdown,
        }
        handler = handlers.get(command)
        if not handler:
            return {"ok": False, "error": f"Unknown command: {command}"}
        return handler(payload)

    def state(self, _payload=None):
        with self._lock:
            try:
                self._estimates_cache = self._finish_estimates()
            except Exception as exc:  # an estimate never breaks the screen
                debug_print(f"DEBUG: finish estimate failed: {exc}")
                self._estimates_cache = {}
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
                "twitch_accounts": self.twitch_accounts_state(),
                "settings": {
                    "mute": self.config.mute,
                    "show_in_viewer": bool(getattr(self.config, "show_in_viewer", True)),
                    "notify_events": notify.routes(self.config),
                    "notify_event_names": notify.EVENTS,
                    "auto_add_games": list(getattr(self.config, "auto_add_games", []) or []),
                    "auto_add_account": getattr(self.config, "auto_add_account", "") or "",
                    "hide_player": self.config.hide_player,
                    "mini_player": self.config.mini_player,
                    "light_mode": bool(getattr(self.config, "light_mode", True)),
                    "light_mode_available": kick_viewer.available(),
                    "force_160p": self.config.force_160p,
                    "stream_quality": self.config.stream_quality,
                    "auto_start": self.config.auto_start,
                    "parallel_accounts": self.config.parallel_accounts,
                    "notifications": self.config.notifications,
                    "notify_kick": bool(getattr(self.config, "notify_kick", True)),
                    "twitch_drops_paused": bool(getattr(self.config, "twitch_drops_paused", False)),
                    "twitch_manual": [dict(e) for e in (getattr(self.config, "twitch_manual", None) or [])],
                    "twitch_reward_alerts": [dict(e) for e in self._reward_alerts()],
                    "notify_twitch": bool(getattr(self.config, "notify_twitch", True)),
                    "notify_batch_seconds": int(getattr(self.config, "notify_batch_seconds", 60)),
                    "notify_pwa_first": bool(getattr(self.config, "notify_pwa_first", False)),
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
                    **{key: bool(getattr(self.config, key, True)) for key in TWITCH_SWITCHES},
                    "twitch_bet": dict(getattr(self.config, "twitch_bet", {}) or {}),
                    "twitch_added_drops": list(getattr(self.config, "twitch_added_drops", []) or []),
                    "twitch_drop_order": list(getattr(self.config, "twitch_drop_order", []) or []),
                    "twitch_drops_mode": drops_mode({k: getattr(self.config, k, False) for k in TWITCH_SWITCHES}),
                },
            }

    def update_settings(self, payload):
        with self._lock:
            for key in ("light_mode", "mute", "hide_player", "mini_player", "force_160p", "auto_start", "dark_mode",
                        "parallel_accounts", "notifications", "notify_kick", "notify_twitch", "notify_pwa_first", "close_to_tray", "auto_claim_rewards", "farm_reward_cases"):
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
            for key in TWITCH_SWITCHES:
                if key in payload:
                    setattr(self.config, key, bool(payload[key]))
            if payload.get("twitch_drops_mode") in TWITCH_DROP_MODES:
                (self.config.twitch_drops, self.config.twitch_drops_all,
                 self.config.twitch_drops_followed_only) = TWITCH_DROP_MODES[payload["twitch_drops_mode"]]
            for key in ("twitch_added_drops", "twitch_drop_order"):
                if isinstance(payload.get(key), list):
                    from core.config import _ids
                    setattr(self.config, key, _ids(payload[key]))
            if isinstance(payload.get("twitch_bet"), dict):
                from core.config import _bet
                self.config.twitch_bet = _bet({**self.config.twitch_bet, **payload["twitch_bet"]})
            if "notify_batch_seconds" in payload:
                try:
                    self.config.notify_batch_seconds = max(0, min(900, int(payload["notify_batch_seconds"])))
                except (TypeError, ValueError):
                    pass
            if isinstance(payload.get("notify_events"), dict):
                table = notify.routes(self.config)
                for event, row in payload["notify_events"].items():
                    if event in table and isinstance(row, dict):
                        for channel in notify.CHANNELS:
                            if channel in row:
                                table[event][channel] = bool(row[channel])
                self.config.notify_events = table
            if isinstance(payload.get("auto_add_games"), list):
                games = []
                for game in payload["auto_add_games"]:
                    name = str(game or "").strip()
                    if name and name.lower() not in {g.lower() for g in games}:
                        games.append(name)
                self.config.auto_add_games = games[:30]
            if "auto_add_account" in payload:
                self.config.auto_add_account = str(payload.get("auto_add_account") or "")
            if payload.get("auto_add_games"):
                # A game just chosen: add its drops now instead of at the next 15-minute round.
                threading.Thread(target=self._auto_add_drops, daemon=True).start()
            self.config.save()
            if "twitch_points" in payload or "twitch_drops" in payload:
                threading.Thread(target=self._twitch_sync_miners, daemon=True).start()
            if {"twitch_drops", "twitch_drops_all", "twitch_drops_followed_only", "twitch_drops_mode", "twitch_added_drops",
                "twitch_drop_order", "auto_add_games"} & set(payload):
                for miner in list(getattr(self, "_twitch_miners", {}).values()):
                    miner.drops_changed()
            if "show_in_viewer" in payload:
                self._place_in_viewer(reposition=True)
            for worker in list(self.workers.values()):
                worker.mute = self.config.mute
                worker.hide_player = self.config.hide_player
                worker.mini_player = self.config.mini_player
                worker.force_160p = self.config.force_160p
                worker.stream_quality = self.config.stream_quality
            return {"ok": True, **self.state()}

    def shutdown(self, _payload=None):
        """Save progress, close every Chrome window and stop background loops.

        Called on the 'shutdown' command and when the UI closes the bridge's stdin.
        """
        with self._lock:
            if self._shutting_down:
                return {"ok": True}
            self._shutting_down = True
        self.stop_queue()
        self._twitch_stop_all()
        for driver in list(self._login_drivers.values()):
            try:
                driver.quit()
            except Exception:
                pass
        self._login_drivers.clear()
        self._running = False
        return {"ok": True}

    VIEW_SESSION_SECONDS = 10 * 60

    # Docker sets this: its players can stay on the virtual screen the viewer shows.
    viewer_layout = False

    ACCOUNT_CHECK_SECONDS = 3 * 60 * 60

    def _emit_state(self):
        self.emit({"type": "state", "state": self.state()})

    def _accept_cookies_later(self, driver):
        time.sleep(1.5)
        try:
            accept_kick_cookies(driver)
        except Exception:
            pass

    def _log(self, message, drop=None, creator=None, platform=None):
        if platform is None:  # Twitch lines say so; a line about a drop or creator is Kick; the rest is general
            platform = "kick" if (drop or creator) else ""
        record = {
            "time": time.strftime("%H:%M:%S"),
            "message": message,
            "drop": drop or "",
            "creator": creator or "",
            "platform": platform,
        }
        self.emit({"type": "log", "log": record})

    def _log_item(self, item, message, creator_url=None):
        self._log(
            message,
            self._drop_title_for_item(item),
            self._streamer_name_from_url(creator_url or item.get("url", "")),
        )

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
                "image": reward.get("image") or "",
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
        estimate = getattr(self, "_estimates_cache", {}).get(item.get("id"), {})
        return {
            "game": item.get("game") or "",
            "game_image": item.get("game_image") or "",
            "kick_counted_minutes": self._kick_counted_last_hour(item.get("id")),
            "wont_finish": bool(estimate.get("wont_finish")),
            "finish_note": estimate.get("note", ""),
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
            "status": self._item_status(item, worker),
            "starts_note": self._starts_note(item),
            "is_manual_link": bool(item.get("is_manual_link")),
        }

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

    def _item_status(self, item, worker):
        if worker:
            return "Watching"
        if item.get("expired") or self._drop_has_ended(item):
            return "Expired"
        if item.get("finished"):
            return "Finished"
        if not self._drop_has_started(item):
            return "Upcoming"  # waits in the queue until the drop starts
        return "Queued"

    def _starts_note(self, item, now=None):
        """'Starts Sat 20 Dec 18:00 (in 3d 4h)' for a drop that has not started; empty otherwise."""
        if item.get("is_manual_link") or item.get("finished"):
            return ""
        start = self._parse_datetime(item.get("campaign_starts_at"))
        now = now or datetime.now(timezone.utc)
        if start is None or start <= now:
            return ""
        left = int((start - now).total_seconds() // 60)
        days, hours, minutes = left // 1440, left % 1440 // 60, left % 60
        if days:
            wait = f"{days}d {hours}h" if hours else f"{days}d"
        elif hours:
            wait = f"{hours}h {minutes}m" if minutes else f"{hours}h"
        else:
            wait = f"{max(1, minutes)}m"
        local = start.astimezone()
        return f"Starts {local.strftime('%a')} {local.day} {local.strftime('%b %H:%M')} (in {wait})"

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
