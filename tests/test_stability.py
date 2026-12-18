import queue
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import core.winui_service as service_module
from backend_patch import patch_backend
from core.browser import _build_chrome_options
from core.winui_service import WinUIBackend


class FakeConfig(SimpleNamespace):
    def __init__(self, items):
        super().__init__(items=items, accounts=[], default_account_id=None, saves=0,
                         parallel_accounts=False, notifications=True, auto_start=False,
                         auto_claim_rewards=True, farm_reward_cases=True, farm_channel="",
                         chromedriver_path="", extension_path="", hide_player=False, mute=True,
                         mini_player=False, force_160p=True, stream_quality="160", close_to_tray=True,
                         dark_mode=True, theme_mode="dark", language="en")

    def save(self):
        self.saves += 1

    def load(self):
        raise AssertionError("the backend must not reload config.json from disk")


def make_backend(items):
    backend = WinUIBackend.__new__(WinUIBackend)
    backend.config = FakeConfig(items)
    backend._lock = threading.RLock()
    backend._actions = queue.Queue()
    backend._ignored_finishes = set()
    backend._last_checkpoint = {}
    backend._last_progress_log = {}
    backend._last_progress_sync = {}
    backend._offline_until = {}
    backend._cookie_status_cache = {}
    backend._starting_lanes = {}
    backend._claiming = set()
    backend._last_claim_attempt = {}
    backend._last_login_notice = {}
    backend._reward_next_check = {}
    backend._reward_checked = set()
    backend._reward_running = set()
    backend._started_at = time.monotonic() - 3600
    backend._reward_pending = {}
    backend._reward_closest = {}
    backend._reward_open = {}
    backend.farm_workers = {}
    backend._farm_urls = {}
    backend._farm_starting = set()
    backend._farm_paused = set()
    backend._farm_retry_at = {}
    backend._farm_avoid = {}
    backend._live_flags = {}
    backend._reward_history = []
    backend._save_reward_history = lambda: None
    backend._drop_history = []
    backend._drop_history_filled = set()
    backend._save_drop_history = lambda: None
    backend.notifications = []
    backend._start_wait_timer = None
    backend._shutting_down = False
    backend._status = "Ready"
    backend.workers = {}
    backend.queue_running = True
    backend.queue_current_idx = None
    backend.queue_current_item_id = None
    backend.logs = []
    backend._log = lambda message, *args, **kwargs: backend.logs.append(message)
    backend._emit_state = lambda: None
    backend.emit = lambda event: backend.notifications.append(event) if event.get("type") == "notify" else None
    return backend


def drain(backend):
    actions = []
    while not backend._actions.empty():
        actions.append(backend._actions.get_nowait())
    return actions


class ProgressAccountingTests(unittest.TestCase):
    def test_checkpoints_only_add_new_seconds(self):
        item = {"id": "a", "url": "https://kick.com/x", "watched_seconds": 30}
        backend = make_backend([item])
        worker = SimpleNamespace(elapsed_seconds=90)

        self.assertEqual(90, backend._commit_worker_elapsed(item, worker))
        worker.elapsed_seconds = 100
        self.assertEqual(10, backend._commit_worker_elapsed(item, worker))
        self.assertEqual(0, backend._commit_worker_elapsed(item, worker))

        self.assertEqual(130, item["watched_seconds"])
        self.assertEqual(0, backend._unsaved_elapsed(worker))

    def test_campaign_time_is_shared_by_campaign_items(self):
        first = {"id": "a", "campaign_id": "c1", "is_global_drop": True, "cumulative_time": 60}
        backend = make_backend([first])
        worker = SimpleNamespace(elapsed_seconds=45)

        backend._commit_worker_elapsed(first, worker)

        self.assertEqual(105, first["cumulative_time"])
        self.assertEqual(105, first["watched_seconds"])

    def test_state_serialization_does_not_double_count_checkpoints(self):
        item = {"id": "a", "url": "https://kick.com/x", "minutes": 10, "watched_seconds": 0}
        backend = make_backend([item])
        worker = SimpleNamespace(elapsed_seconds=120)
        backend.workers["a"] = worker
        backend._commit_worker_elapsed(item, worker)
        worker.elapsed_seconds = 150

        with patch.object(backend, "_account_name", return_value="me"):
            serialized = backend._serialize_item(0, item)

        self.assertEqual(150, serialized["watched_seconds"])


class WorkerFinishTests(unittest.TestCase):
    def test_offline_finish_queues_recovery_without_network_calls(self):
        item = {"id": "a", "url": "https://kick.com/off", "watched_seconds": 0, "campaign_channels": []}
        backend = make_backend([item])
        backend.queue_current_item_id = "a"
        backend.workers["a"] = SimpleNamespace(elapsed_seconds=42, ended_because_offline=True, ended_because_wrong_category=False)

        with patch_backend("kick_live_status_by_api", side_effect=AssertionError("network under lock")):
            backend._on_worker_finish("a", 42, False)

        self.assertEqual([("recover", "a")], drain(backend))
        self.assertEqual(42, item["watched_seconds"])
        self.assertNotIn("a", backend.workers)

    def test_completed_finish_moves_to_next_item(self):
        item = {"id": "a", "url": "https://kick.com/x", "minutes": 1, "watched_seconds": 0}
        backend = make_backend([item, {"id": "b", "url": "https://kick.com/y"}])
        backend.queue_current_item_id = "a"
        backend.workers["a"] = SimpleNamespace(elapsed_seconds=60, ended_because_offline=False, ended_because_wrong_category=False)

        backend._on_worker_finish("a", 60, True)

        self.assertTrue(item["finished"])
        self.assertEqual([("run_after", "a")], drain(backend))


class QueueOrderTests(unittest.TestCase):
    def test_queue_wraps_around_to_earlier_items(self):
        items = [{"id": "a", "url": "https://kick.com/a"}, {"id": "b", "url": "https://kick.com/b", "finished": True}]
        backend = make_backend(items)

        backend._run_queue_from(2)

        self.assertEqual([("start_item", "a")], drain(backend))

    def test_queue_keeps_running_while_drops_wait_for_live_creators(self):
        items = [{"id": "a", "url": "https://kick.com/a"}]
        backend = make_backend(items)
        backend._offline_until["a"] = time.monotonic() + 60

        backend._run_queue_from(0)

        self.assertTrue(backend.queue_running)
        self.assertEqual("Waiting for a live streamer", backend._status)
        self.assertEqual([], drain(backend))

    def test_queue_stops_when_everything_is_finished(self):
        backend = make_backend([{"id": "a", "url": "https://kick.com/a", "finished": True}])

        backend._run_queue_from(0)

        self.assertFalse(backend.queue_running)


class CreatorSwitchTests(unittest.TestCase):
    def campaign_item(self):
        return {
            "id": "a",
            "url": "https://kick.com/one",
            "campaign_channels": [
                {"url": "https://kick.com/one"},
                {"url": "https://kick.com/two"},
                {"url": "https://kick.com/three"},
            ],
            "tried_channels": [],
        }

    def test_switches_to_first_live_creator(self):
        item = self.campaign_item()
        backend = make_backend([item])
        with patch_backend("kick_live_status_by_api", side_effect=lambda url: url.endswith("three")):
            self.assertTrue(backend._switch_to_live_alternative("a"))
        self.assertEqual("https://kick.com/three", item["url"])

    def test_rotates_creators_when_kick_api_does_not_answer(self):
        item = self.campaign_item()
        backend = make_backend([item])
        with patch_backend("kick_live_status_by_api", return_value=None):
            self.assertTrue(backend._switch_to_live_alternative("a"))
        self.assertEqual("https://kick.com/two", item["url"])

    def test_reports_no_alternative_when_all_offline(self):
        item = self.campaign_item()
        backend = make_backend([item])
        with patch_backend("kick_live_status_by_api", return_value=False):
            self.assertFalse(backend._switch_to_live_alternative("a"))
        self.assertEqual("https://kick.com/one", item["url"])


class ChromeOptionsTests(unittest.TestCase):
    def test_every_start_attempt_gets_fresh_options(self):
        first = _build_chrome_options(True, 800, 600, "C:/profile", None)
        second = _build_chrome_options(True, 800, 600, "C:/profile", None)
        self.assertIsNot(first, second)
        self.assertIn("--user-data-dir=C:/profile", first.arguments)



class LegacyDataMigrationTests(unittest.TestCase):
    def test_copies_old_data_once_and_never_overwrites(self):
        import os
        import tempfile
        from utils.helpers import _migrate_portable_data

        with tempfile.TemporaryDirectory() as old, tempfile.TemporaryDirectory() as new:
            os.makedirs(os.path.join(old, "cookies", "accounts", "me"))
            with open(os.path.join(old, "config.json"), "w") as f:
                f.write('{"items": [1]}')
            with open(os.path.join(old, "cookies", "accounts", "me", "kick.com.json"), "w") as f:
                f.write("[]")

            _migrate_portable_data(old, new, folders=("cookies",), files=("config.json",))
            self.assertTrue(os.path.exists(os.path.join(new, "cookies", "accounts", "me", "kick.com.json")))

            with open(os.path.join(new, "config.json"), "w") as f:
                f.write('{"items": []}')
            _migrate_portable_data(old, new, folders=("cookies",), files=("config.json",))
            with open(os.path.join(new, "config.json")) as f:
                self.assertEqual('{"items": []}', f.read())
            self.assertTrue(os.path.exists(os.path.join(old, "config.json")))

    def test_missing_legacy_folder_is_ignored(self):
        import tempfile
        from utils.helpers import _migrate_portable_data

        with tempfile.TemporaryDirectory() as new:
            _migrate_portable_data(None, new)
            _migrate_portable_data("Z:/does/not/exist", new)


class ParallelAccountTests(unittest.TestCase):
    def items(self):
        return [
            {"id": "a1", "url": "https://kick.com/a1", "account_id": "alice"},
            {"id": "a2", "url": "https://kick.com/a2", "account_id": "alice"},
            {"id": "b1", "url": "https://kick.com/b1", "account_id": "bob"},
        ]

    def test_one_stream_per_account_when_parallel(self):
        backend = make_backend(self.items())
        backend.config.parallel_accounts = True

        backend._run_queue_from(0)

        self.assertEqual([("start_item", "a1"), ("start_item", "b1")], drain(backend))
        self.assertEqual({"alice": "a1", "bob": "b1"}, backend._starting_lanes)

    def test_single_stream_when_parallel_is_off(self):
        backend = make_backend(self.items())

        backend._run_queue_from(0)

        self.assertEqual([("start_item", "a1")], drain(backend))

    def test_finished_account_lane_is_refilled_while_other_watches(self):
        backend = make_backend(self.items())
        backend.config.parallel_accounts = True
        backend.workers["b1"] = SimpleNamespace(elapsed_seconds=0)

        backend._run_queue_from(0)

        self.assertEqual([("start_item", "a1")], drain(backend))
        self.assertTrue(backend.queue_running)

    def test_queue_does_not_finish_while_a_worker_runs(self):
        items = self.items()
        for item in items[:2]:
            item["finished"] = True
        backend = make_backend(items)
        backend.config.parallel_accounts = True
        backend.workers["b1"] = SimpleNamespace(elapsed_seconds=0)

        backend._run_queue_from(0)

        self.assertTrue(backend.queue_running)
        self.assertEqual([], backend.notifications)


class ClaimDetectionTests(unittest.TestCase):
    def test_detects_finished_unclaimed_reward(self):
        backend = make_backend([])
        self.assertTrue(backend._has_claimable_reward({"rewards": [{"progress": 1.0, "claimed": False}]}))
        self.assertTrue(backend._has_claimable_reward({"progress_units": 60, "rewards": [{"required_units": 30}]}))
        self.assertFalse(backend._has_claimable_reward({"rewards": [{"progress": 1.0, "claimed": True}]}))
        self.assertFalse(backend._has_claimable_reward({"progress_units": 10, "rewards": [{"required_units": 30, "progress": 0.3}]}))

    def test_queue_finished_sends_notification(self):
        backend = make_backend([{"id": "a", "url": "https://kick.com/a", "finished": True}])
        backend._run_queue_from(0)
        self.assertEqual("Kick · Queue finished", backend.notifications[0]["title"])

    def test_notifications_can_be_turned_off(self):
        backend = make_backend([{"id": "a", "url": "https://kick.com/a", "finished": True}])
        backend.config.notifications = False
        backend._run_queue_from(0)
        self.assertEqual([], backend.notifications)


if __name__ == "__main__":
    unittest.main()


class RewardCaseTests(unittest.TestCase):
    CHALLENGES = [
        {"id": "d", "name": "Daily Reward", "status": "in_progress", "recurrence": "daily",
         "condition": {"progress": 2, "threshold": 60, "type": "watch_time_minutes"}},
        {"id": "s", "name": "Sunset Reward Case", "status": "claimed", "recurrence": "daily",
         "condition": {"progress": 180, "threshold": 180}},
        {"id": "w", "name": "Weekly Reward", "status": "in_progress", "recurrence": "weekly",
         "condition": {"progress": 2, "threshold": 600}},
    ]

    def make(self):
        backend = make_backend([{"id": "i1", "url": "https://kick.com/x", "account_id": "a1"}])
        backend.config.accounts = [{"id": "a1", "name": "Main"}, {"id": "a2", "name": "Alt"}]
        backend._cookies_valid = lambda account_id: True
        return backend

    def test_parse_and_titles(self):
        from core.api import parse_reward_challenges, reward_challenge_title, reward_challenge_remaining
        parsed = parse_reward_challenges({"data": self.CHALLENGES + [{"no": "id"}]})
        self.assertEqual(["d", "s", "w"], [c["id"] for c in parsed])
        self.assertEqual("Daily Reward", reward_challenge_title(parsed[0]))
        self.assertEqual("Weekly reward", reward_challenge_title({"id": "x", "recurrence": "weekly"}))
        self.assertEqual(58, reward_challenge_remaining(parsed[0]))

    def test_interval_follows_closest_case(self):
        self.assertEqual(59 * 60, WinUIBackend._reward_check_interval(self.CHALLENGES))
        nearly = [{"status": "in_progress", "condition": {"progress": 59, "threshold": 60}}]
        self.assertEqual(service_module.REWARD_MIN_INTERVAL_SECONDS, WinUIBackend._reward_check_interval(nearly))
        self.assertEqual(service_module.REWARD_MAX_INTERVAL_SECONDS, WinUIBackend._reward_check_interval([]))

    def test_first_check_for_every_account_then_on_schedule(self):
        backend = self.make()
        now = time.monotonic()
        self.assertEqual(["a1", "a2"], backend._reward_accounts_due(now))

        backend._reward_checked = {"a1", "a2"}
        backend._reward_next_check = {"a1": now - 1, "a2": now - 1}
        # A running queue farms reward cases, so every account is checked on schedule.
        self.assertEqual(["a1", "a2"], backend._reward_accounts_due(now))
        backend.queue_running = False
        self.assertEqual([], backend._reward_accounts_due(now))

        backend.workers = {"i1": object()}
        self.assertEqual(["a1"], backend._reward_accounts_due(now))
        backend._reward_next_check["a1"] = now + 60
        self.assertEqual([], backend._reward_accounts_due(now))

    def test_disabled_setting_and_startup_delay(self):
        backend = self.make()
        backend.config.auto_claim_rewards = False
        self.assertEqual([], backend._reward_accounts_due(time.monotonic()))
        backend.config.auto_claim_rewards = True
        backend._started_at = time.monotonic()
        self.assertEqual([], backend._reward_accounts_due(time.monotonic()))

    def test_claimed_cases_are_logged_and_notified(self):
        backend = self.make()
        backend._reward_running.add("a1")
        result = {"ok": True, "claimed": ["Daily Reward"], "challenges": self.CHALLENGES}
        with patch_backend("claim_reward_cases", return_value=result) as claim:
            backend._check_reward_cases("a1")
        claim.assert_called_once_with(account_id="a1")
        self.assertIn("a1", backend._reward_checked)
        self.assertNotIn("a1", backend._reward_running)
        self.assertTrue(any("Daily Reward" in line for line in backend.logs))
        self.assertEqual("Kick · Reward case claimed", backend.notifications[0]["title"])
        self.assertGreater(backend._reward_next_check["a1"], time.monotonic() + 50 * 60)

    def test_failed_check_retries_later(self):
        backend = self.make()
        with patch_backend("claim_reward_cases", return_value={"ok": False, "error": "403"}):
            backend._check_reward_cases("a1")
        self.assertEqual([], backend.notifications)
        self.assertGreater(backend._reward_next_check["a1"], time.monotonic())


class FakeFarmWorker:
    def __init__(self, url, minutes, **kwargs):
        self.url = url
        self.kwargs = kwargs
        self.started = False
        self.stopped = False
        self.ended_because_offline = False

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True


class RewardFarmTests(unittest.TestCase):
    def make(self, parallel=True):
        backend = make_backend([])
        backend.config.parallel_accounts = parallel
        backend.config.accounts = [{"id": "a1", "name": "Main"}, {"id": "a2", "name": "Alt"}]
        backend._cookies_valid = lambda account_id: True
        backend._reward_pending = {"a1": True, "a2": True}
        return backend

    def start(self, backend, account_id, url="https://kick.com/top"):
        backend._farm_starting.add(account_id)
        with patch_backend("StreamWorker", FakeFarmWorker),                 patch.object(backend, "_pick_farm_url", return_value=url):
            backend._start_farm(account_id)
        return backend.farm_workers.get(account_id)

    def test_each_idle_account_with_open_cases_farms(self):
        backend = self.make()
        self.assertEqual(["a1", "a2"], backend._farm_candidates())
        backend._reward_pending["a2"] = False
        self.assertEqual(["a1"], backend._farm_candidates())
        backend.queue_running = False
        self.assertEqual([], backend._farm_candidates())

    def test_without_parallel_accounts_one_stream_at_a_time(self):
        backend = self.make(parallel=False)
        self.assertEqual(["a1"], backend._farm_candidates())
        self.start(backend, "a1")
        self.assertEqual([], backend._farm_candidates())

    def test_farm_uses_its_own_profile_and_shows_a_row(self):
        backend = self.make()
        backend._reward_closest["a1"] = {"name": "Daily Reward", "progress": 2, "threshold": 60, "checked_at": time.monotonic()}
        worker = self.start(backend, "a1")
        self.assertTrue(worker.started)
        self.assertTrue(worker.kwargs["profile_dir"].endswith("a1-cases"))
        self.assertNotIn("a1", backend._farm_starting)
        rows = backend._farm_rows()
        self.assertEqual("farm:a1", rows[0]["id"])
        self.assertEqual(3600, rows[0]["target_seconds"])
        self.assertIn("Daily Reward", rows[0]["drop"])
        self.assertTrue(rows[0]["is_reward_case"])
        self.assertFalse(rows[0]["live"])
        backend.emit = lambda event: None
        backend.state = lambda: {}
        backend._on_farm_update("a1", worker, True)
        self.assertTrue(backend._farm_rows()[0]["live"])

    def test_a_drop_takes_over_the_account(self):
        backend = self.make()
        first = self.start(backend, "a1")
        second = self.start(backend, "a2")
        backend._yield_farm_lane({"account_id": "a1"})
        time.sleep(0.05)
        self.assertTrue(first.stopped)
        self.assertFalse(second.stopped)
        self.assertEqual(["a2"], list(backend.farm_workers))

    def test_busy_drop_lane_blocks_farming(self):
        backend = self.make()
        backend._starting_lanes = {"a1": "drop"}
        self.assertEqual(["a2"], backend._farm_candidates())

    def test_offline_stream_is_avoided_next_time(self):
        backend = self.make()
        worker = self.start(backend, "a1", "https://kick.com/gone")
        worker.ended_because_offline = True
        backend._on_farm_finish("a1", worker)
        self.assertNotIn("a1", backend.farm_workers)
        self.assertIn("https://kick.com/gone", backend._farm_avoid["a1"])

    def test_removing_the_row_pauses_farming_until_restart(self):
        backend = self.make()
        backend.state = lambda: {}
        self.start(backend, "a1")
        backend.remove({"item_id": "farm:a1"})
        self.assertEqual(["a2"], backend._farm_candidates())

    def test_empty_queue_keeps_running_for_cases(self):
        backend = self.make()
        backend._run_queue_from(0)
        self.assertTrue(backend.queue_running)
        backend.config.farm_reward_cases = False
        backend._run_queue_from(0)
        self.assertFalse(backend.queue_running)

    def test_check_marks_accounts_done(self):
        backend = self.make()
        claimed = [{"id": "d", "name": "Daily Reward", "status": "claimed", "condition": {"progress": 60, "threshold": 60}}]
        with patch_backend("claim_reward_cases", return_value={"ok": True, "claimed": [], "challenges": claimed}):
            backend._check_reward_cases("a1")
        self.assertIs(False, backend._reward_pending["a1"])
        self.assertFalse(backend._farm_wanted("a1"))
        self.assertTrue(backend._farm_wanted("a2"))

    def test_channel_names_are_normalised(self):
        from core.api import normalize_channel_url
        self.assertEqual("https://kick.com/xqc", normalize_channel_url("xqc"))
        self.assertEqual("https://kick.com/xqc", normalize_channel_url("kick.com/xqc"))
        self.assertEqual("https://kick.com/xqc", normalize_channel_url("https://kick.com/xqc/videos"))
        self.assertEqual("", normalize_channel_url("  "))


class RewardHistoryTests(unittest.TestCase):
    def make(self):
        backend = make_backend([])
        backend.config.accounts = [{"id": "a1", "name": "Main"}]
        return backend

    def test_prize_from_winner_and_duplicate(self):
        from core.api import reward_prize
        won = reward_prize({"id": "d", "name": "Daily Reward", "window": {"starts_at": "2026-12-11T00:00:00Z"},
                            "winner": {"card_url": "https://cdn/x/GOAT_Legendary_card_ab12.png", "type": "badge"}})
        self.assertEqual(("GOAT", "legendary", "badge", False), (won["item"], won["rarity"], won["type"], won["duplicate"]))
        dup = reward_prize({"id": "d", "name": "Daily Reward", "consolation": {"watch_time_minutes": 15}})
        self.assertTrue(dup["duplicate"])
        self.assertEqual(15, dup["watch_minutes"])
        named = reward_prize({"id": "s", "winner": {"name": "PogKick", "rarity": "Epic", "type": "emote", "thumbnail_url": "u"}})
        self.assertEqual(("PogKick", "epic"), (named["item"], named["rarity"]))

    def test_records_each_case_once_newest_first(self):
        backend = self.make()
        events = []
        backend.emit = events.append
        prize = {"challenge_id": "d", "case": "Daily Reward", "window_start": "2026-12-10T00:00:00Z",
                 "item": "Wave", "rarity": "common", "type": "emote", "image": "", "duplicate": False, "watch_minutes": 0}
        old = backend._record_rewards("a1", [prize], claimed_now=False)
        self.assertEqual("2026-12-10T00:00:00Z", old[0]["claimed_at"])
        self.assertEqual([], backend._record_rewards("a1", [prize], claimed_now=True))
        new = backend._record_rewards("a1", [{**prize, "window_start": "2026-12-11T00:00:00Z", "item": "GOAT"}], claimed_now=True)
        self.assertEqual(1, len(new))
        self.assertEqual(["GOAT", "Wave"], [e["item"] for e in backend.reward_history()["history"]])
        self.assertEqual("Main", new[0]["account"])
        self.assertEqual("reward_history", events[-1]["type"])
        self.assertEqual("GOAT (Common emote)", WinUIBackend._prize_text(new[0]))

    def test_claim_logs_and_notifies_the_prize(self):
        backend = self.make()
        prize = {"challenge_id": "d", "case": "Daily Reward", "window_start": "w", "item": "GOAT",
                 "rarity": "legendary", "type": "badge", "image": "", "duplicate": False, "watch_minutes": 0}
        result = {"ok": True, "claimed": ["Daily Reward"], "rewards": [prize], "opened": [], "challenges": []}
        with patch_backend("claim_reward_cases", return_value=result):
            backend._check_reward_cases("a1")
        self.assertEqual(1, len(backend._reward_history))
        self.assertIn("GOAT (Legendary badge)", backend.notifications[-1]["message"])


class GeneralDropTests(unittest.TestCase):
    CAMPAIGN = {"id": "c1", "name": "CS2 Major", "game": "Counter-Strike 2", "channels": [],
                "category": {"id": 1552, "slug": "counter-strike-2"},
                "rewards": [{"name": "Skin", "required_units": 30}]}

    def make(self):
        backend = make_backend([])
        added = []

        def add(**values):
            item = {"id": f"i{len(added) + 1}", "tried_channels": [], **values}
            added.append(item)
            backend.config.items.append(item)
        backend.config.add = add
        return backend

    def test_campaign_without_channels_becomes_general(self):
        backend = self.make()
        self.assertTrue(backend._add_or_update_campaign(self.CAMPAIGN, "a1"))
        item = backend.config.items[0]
        self.assertTrue(item["is_general_drop"])
        self.assertEqual(1552, item["required_category_id"])
        self.assertEqual("", item["url"])
        self.assertEqual("Top stream", backend._serialize_item(0, item)["creator"])
        self.assertFalse(backend._add_or_update_campaign({**self.CAMPAIGN, "id": "c2", "category": {}}, "a1"))

    def test_picks_most_watched_and_skips_tried(self):
        backend = self.make()
        backend._add_or_update_campaign(self.CAMPAIGN, "a1")
        backend._log_item = lambda *args, **kwargs: None
        streams = [{"url": "https://kick.com/gaules", "username": "gaules", "viewers": 5000},
                   {"url": "https://kick.com/eslcs", "username": "eslcs", "viewers": 3000}]
        with patch_backend("fetch_category_live_channels", return_value=streams) as fetch:
            self.assertEqual("https://kick.com/gaules", backend._refresh_general_channels("i1"))
            fetch.assert_called_with(1552, limit=12)
            backend.config.items[0]["tried_channels"] = ["https://kick.com/gaules"]
            self.assertEqual("https://kick.com/eslcs", backend._refresh_general_channels("i1"))
            backend.config.items[0]["tried_channels"] = ["https://kick.com/gaules", "https://kick.com/eslcs"]
            self.assertEqual("https://kick.com/gaules", backend._refresh_general_channels("i1"))
        with patch_backend("fetch_category_live_channels", return_value=[]):
            self.assertIsNone(backend._refresh_general_channels("i1"))

    def test_resolves_category_from_slug(self):
        backend = self.make()
        backend._add_or_update_campaign({**self.CAMPAIGN, "category": {}, "game_slug": "counter-strike-2"}, "a1")
        backend._log_item = lambda *args, **kwargs: None
        with patch_backend("resolve_category_id", return_value=1552),              patch_backend("fetch_category_live_channels", return_value=[]) as fetch:
            backend._refresh_general_channels("i1")
        fetch.assert_called_with(1552, limit=12)
        self.assertEqual(1552, backend.config.items[0]["required_category_id"])


class OpenRewardCaseTests(unittest.TestCase):
    def test_every_open_case_is_listed_closest_first(self):
        backend = make_backend([])
        backend.config.accounts = [{"id": "a1", "name": "Main"}]
        challenges = [
            {"id": "w", "name": "Weekly Reward", "status": "in_progress", "recurrence": "weekly",
             "condition": {"progress": 34, "threshold": 600}},
            {"id": "x", "name": "Christmas Reward Case", "status": "in_progress", "recurrence": "daily",
             "condition": {"progress": 30, "threshold": 180},
             "active_period": {"ends_at": "2026-12-26T00:00:00Z"}, "window": {"ends_at": "2026-12-12T00:00:00Z"}},
            {"id": "d", "name": "Daily Reward", "status": "in_progress", "recurrence": "daily",
             "condition": {"progress": 30, "threshold": 60}},
        ]
        result = {"ok": True, "claimed": [], "rewards": [], "opened": [], "challenges": challenges}
        with patch_backend("claim_reward_cases", return_value=result):
            backend._check_reward_cases("a1")
        rows = backend._reward_case_rows()
        self.assertEqual(["Daily Reward", "Christmas Reward Case", "Weekly Reward"], [r["name"] for r in rows])
        self.assertEqual((1800, 10800), (rows[1]["watched_seconds"], rows[1]["target_seconds"]))
        self.assertEqual("2026-12-26T00:00:00Z", rows[1]["ends_at"])
        self.assertEqual("Main", rows[0]["account"])
        self.assertEqual(3, len(backend.state()["reward_cases"]))
        self.assertEqual([], backend._reward_case_rows({"other"}))


class StartQueueTests(unittest.TestCase):
    def test_start_does_not_stop_a_running_queue(self):
        backend = make_backend([])
        backend.queue_running = True
        backend.farm_workers = {"a1": object()}
        backend.stop_queue = lambda *_: self.fail("start_queue must not stop the queue")
        backend.state = lambda *_: {"queue_running": backend.queue_running}
        self.assertTrue(backend.start_queue()["queue_running"])


class HiddenWindowTests(unittest.TestCase):
    def test_offscreen_position_is_past_every_monitor(self):
        from core import hidden_window
        x, y = hidden_window.offscreen_position(1280, 800)
        if hidden_window._IS_WINDOWS:
            import ctypes
            self.assertLessEqual(x + 1280, ctypes.windll.user32.GetSystemMetrics(76))
            self.assertLessEqual(y + 800, ctypes.windll.user32.GetSystemMetrics(77))
        else:
            self.assertLess(x + 1280, 0)

    def test_hidden_player_never_uses_headless(self):
        from core.worker import StreamWorker
        worker = StreamWorker("https://kick.com/x", 0, hide_player=True, mini_player=False)
        self.assertTrue(worker.hidden_window)
        self.assertFalse(StreamWorker("https://kick.com/x", 0, hide_player=True, mini_player=True).hidden_window)


class PrizeNameTests(unittest.TestCase):
    def test_id_only_prizes_get_a_readable_label(self):
        from core.api import reward_prize, readable_prize
        emote = reward_prize({"id": "d", "winner": {"card_url": "https://ext.cdn.kick.com/chat/emotes/cards/a582899f-89f0-430f-94ed-a0ef591c5469.png",
                                                    "rarity": "uncommon", "thumbnail_url": "https://files.kick.com/emotes/5748085/fullsize"}})
        self.assertEqual("Uncommon emote", emote["item"])
        case = reward_prize({"id": "x", "winner": {"card_url": "", "rarity": "rare",
                                                   "thumbnail_url": "https://content.kick.com/public/rewards/thumbnails/01a258e3-4d30-75bd-aa76-d138995ffd5d.webp"}})
        self.assertEqual("Rare item", case["item"])
        self.assertTrue(case["image"].endswith(".webp"))
        old = readable_prize({"item": "01a258e3-4d30-75bd-aa76-d138995ffd5d", "rarity": "uncommon", "type": "", "image": ""})
        self.assertEqual("Uncommon item", old["item"])
        self.assertEqual("GOAT", readable_prize({"item": "GOAT", "rarity": "legendary"})["item"])


class AddedDropProgressTests(unittest.TestCase):
    def test_progress_sync_never_uses_headless_chrome(self):
        import pathlib
        files = [pathlib.Path("core/winui_service.py"), *pathlib.Path("core/service").glob("*.py")]
        for path in files:
            self.assertNotIn("headless=True", path.read_text(encoding="utf-8"), path)

    def test_added_drop_starts_from_progress_kick_reports(self):
        backend = make_backend([])

        def add(**values):
            backend.config.items.append({**values, "cumulative_time": 0, "watched_seconds": 0})
        backend.config.add = add
        campaign = {"id": "c1", "name": "Sunset Drop", "game": "GTA", "minutes": 15000, "progress_units": 5665,
                    "game_slug": "gta", "category": {"id": 13155, "slug": "gta"}, "channels": [], "rewards": [{"name": "SunsetK", "required_units": 15000}]}
        self.assertTrue(backend._add_or_update_campaign(campaign, "acc"))
        item = backend.config.items[-1]
        self.assertEqual(5665 * 60, item["cumulative_time"])
        self.assertEqual(5665 * 60, item["watched_seconds"])

    def test_sync_progress_needs_an_account(self):
        backend = make_backend([])
        result = backend.sync_progress({})
        self.assertFalse(result["ok"])
        self.assertIn("account", result["error"])
