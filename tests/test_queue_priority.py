"""Queue order: drops can be moved, and a higher drop takes over the lane when it can run."""
import queue
import threading
import unittest
from types import SimpleNamespace
from unittest import mock

from core.winui_service import WinUIBackend


def backend_with(items, playing=None):
    backend = WinUIBackend.__new__(WinUIBackend)
    backend._lock = threading.RLock()
    backend.config = SimpleNamespace(items=items, parallel_accounts=False, default_account_id="a", save=mock.Mock(),
                                     accounts=[])
    backend.queue_running = True
    backend.workers = {}
    backend._starting_lanes = {}
    backend._offline_until = {}
    backend._actions = queue.Queue()
    backend._ignored_finishes = set()
    backend._last_checkpoint = {}
    backend._status = ""
    backend.queue_current_idx = None
    backend.queue_current_item_id = None
    for name in ("_emit_state", "_log_item", "_log", "_save_worker_progress", "_schedule_start_wait"):
        setattr(backend, name, mock.Mock())
    backend.state = mock.Mock(return_value={})
    if playing:
        backend.workers[playing] = mock.Mock()
    return backend


def drop(item_id, **extra):
    return {"id": item_id, "url": f"https://kick.com/{item_id}", **extra}


class QueuePriorityTests(unittest.TestCase):
    def test_move_up_and_down(self):
        backend = backend_with([drop("gta"), drop("rust")])
        backend.move_item({"item_id": "rust", "direction": "up"})
        self.assertEqual(["rust", "gta"], [i["id"] for i in backend.config.items])
        backend.move_item({"item_id": "rust", "direction": "up"})  # already first: stays
        self.assertEqual(["rust", "gta"], [i["id"] for i in backend.config.items])
        backend.move_item({"item_id": "rust", "direction": "down"})
        self.assertEqual(["gta", "rust"], [i["id"] for i in backend.config.items])

    def test_move_steps_over_hidden_claimed_drops(self):
        backend = backend_with([drop("gta"), drop("old", claimed=True), drop("rust")])
        backend.move_item({"item_id": "rust", "direction": "up"})
        self.assertEqual(["rust", "old", "gta"], [i["id"] for i in backend.config.items])

    def test_reorder_wakes_the_queue(self):
        backend = backend_with([drop("gta"), drop("rust")])
        backend.move_item({"item_id": "rust", "direction": "up"})
        self.assertEqual(("run_from", 0), backend._actions.get_nowait())

    def test_higher_drop_takes_over_the_lane(self):
        backend = backend_with([drop("rust"), drop("gta")], playing="gta")
        gta_worker = backend.workers["gta"]
        backend._run_queue_from(0, preempt=True)
        gta_worker.stop.assert_called_once()
        self.assertNotIn("gta", backend.workers)
        self.assertIn("gta", backend._ignored_finishes)  # its stop is not counted as an ending
        backend._save_worker_progress.assert_called_once()
        self.assertEqual(("start_item", "rust"), backend._actions.get_nowait())

    def test_no_take_over_after_a_drop_ends(self):
        backend = backend_with([drop("rust"), drop("gta")], playing="gta")
        backend._run_queue_from(0)  # run_after path: no preempt
        backend.workers["gta"].stop.assert_not_called()

    def test_drop_not_started_yet_does_not_take_over(self):
        backend = backend_with([drop("rust", campaign_starts_at="2999-01-01T00:00:00Z"), drop("gta")], playing="gta")
        backend._run_queue_from(0, preempt=True)
        backend.workers["gta"].stop.assert_not_called()
        backend._schedule_start_wait.assert_called()  # wakes the queue when Rust starts

    def test_lower_drop_never_takes_over(self):
        backend = backend_with([drop("gta"), drop("rust")], playing="gta")
        backend._run_queue_from(0, preempt=True)
        backend.workers["gta"].stop.assert_not_called()


class RewardLineTests(unittest.TestCase):
    def test_each_reward_gets_its_own_progress(self):
        backend = backend_with([])
        item = {"reward_minutes": [{"name": "Sleigh Box", "minutes": 60}, {"name": "Cookie Knife", "minutes": 120}]}
        lines = backend._reward_lines(item, 90 * 60)
        self.assertEqual([("Sleigh Box", 3600, 3600, True), ("Cookie Knife", 7200, 5400, False)],
                         [(r["name"], r["target_seconds"], r["watched_seconds"], r["done"]) for r in lines])

    def test_one_reward_keeps_the_single_line(self):
        backend = backend_with([])
        self.assertEqual([], backend._reward_lines({"reward_minutes": [{"name": "Only", "minutes": 60}]}, 0))
        self.assertEqual([], backend._reward_lines({}, 0))


class AddCampaignTests(unittest.TestCase):
    def test_every_value_is_a_parameter_of_config_add(self):
        # Regression: reward_minutes was passed to the real Config.add(), which did not accept it.
        import inspect
        import re
        from core.config import Config
        from core.winui_service import WinUIBackend
        source = inspect.getsource(WinUIBackend._add_or_update_campaign)
        block = source[source.index('"reward_minutes": self._campaign_reward_minutes(campaign)') - 1500:]
        block = block[:block.index("self.config.add(**values)")]
        keys = set(re.findall(r'^\s*"(\w+)":', block[block.index("values = {"):], re.M))
        keys -= {"is_general_drop", "category_slug", "game_image"}  # popped into extra before the call
        accepted = set(inspect.signature(Config.add).parameters)
        self.assertIn("reward_minutes", keys)
        self.assertEqual(set(), keys - accepted)


class ViewerLayoutTests(unittest.TestCase):
    def _backend(self, on, docker=True):
        backend = backend_with([drop("rust"), drop("gta")], playing="gta")
        backend.config.show_in_viewer = on
        backend.viewer_layout = docker
        backend.farm_workers = {}
        worker = backend.workers["gta"]
        worker.viewer_index = None
        worker.driver = None
        return backend, worker

    def test_docker_puts_players_in_the_viewer_by_default(self):
        backend, worker = self._backend(True)
        backend._place_in_viewer()
        self.assertEqual(0, worker.viewer_index)

    def test_setting_off_or_windows_keeps_them_hidden(self):
        backend, worker = self._backend(False)
        backend._place_in_viewer()
        self.assertIsNone(worker.viewer_index)
        backend, worker = self._backend(True, docker=False)
        backend._place_in_viewer()
        self.assertIsNone(worker.viewer_index)


class StaleChromeLockTests(unittest.TestCase):
    @unittest.skipUnless(hasattr(__import__("os"), "symlink") and __import__("os").name == "posix", "Linux lock links")
    def test_lock_from_an_old_container_is_removed(self):
        import os
        import tempfile
        from core.browser import clear_stale_profile_lock
        with tempfile.TemporaryDirectory() as profile:
            os.symlink("old-container-host-123", os.path.join(profile, "SingletonLock"))
            open(os.path.join(profile, "SingletonCookie"), "w").close()
            self.assertTrue(clear_stale_profile_lock(profile))
            self.assertFalse(os.path.lexists(os.path.join(profile, "SingletonLock")))
            self.assertFalse(os.path.exists(os.path.join(profile, "SingletonCookie")))

    def test_no_lock_is_left_alone(self):
        import tempfile
        from core.browser import clear_stale_profile_lock
        with tempfile.TemporaryDirectory() as profile:
            self.assertFalse(clear_stale_profile_lock(profile))


if __name__ == "__main__":
    unittest.main()
