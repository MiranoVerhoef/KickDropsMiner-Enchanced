import queue
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import core.winui_service as service_module
from core.browser import _build_chrome_options
from core.winui_service import WinUIBackend


class FakeConfig(SimpleNamespace):
    def __init__(self, items):
        super().__init__(items=items, accounts=[], default_account_id=None, saves=0,
                         parallel_accounts=False, notifications=True, auto_start=False)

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

        with patch.object(service_module, "kick_live_status_by_api", side_effect=AssertionError("network under lock")):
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
        with patch.object(service_module, "kick_live_status_by_api", side_effect=lambda url: url.endswith("three")):
            self.assertTrue(backend._switch_to_live_alternative("a"))
        self.assertEqual("https://kick.com/three", item["url"])

    def test_rotates_creators_when_kick_api_does_not_answer(self):
        item = self.campaign_item()
        backend = make_backend([item])
        with patch.object(service_module, "kick_live_status_by_api", return_value=None):
            self.assertTrue(backend._switch_to_live_alternative("a"))
        self.assertEqual("https://kick.com/two", item["url"])

    def test_reports_no_alternative_when_all_offline(self):
        item = self.campaign_item()
        backend = make_backend([item])
        with patch.object(service_module, "kick_live_status_by_api", return_value=False):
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
        self.assertEqual("Queue finished", backend.notifications[0]["title"])

    def test_notifications_can_be_turned_off(self):
        backend = make_backend([{"id": "a", "url": "https://kick.com/a", "finished": True}])
        backend.config.notifications = False
        backend._run_queue_from(0)
        self.assertEqual([], backend.notifications)


if __name__ == "__main__":
    unittest.main()
