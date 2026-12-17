"""Light mode: watching Kick through the viewer connection instead of Chrome."""
import os
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import api, kick_viewer, light_worker  # noqa: E402
from core.light_worker import LightStreamWorker  # noqa: E402
from core.worker import StreamWorker  # noqa: E402
from tests.test_queue_priority import backend_with, drop  # noqa: E402

LIVE = {"id": 77, "livestream": {"id": 9001, "is_live": True, "categories": [{"id": 13}]}}


class FakeViewer:
    def __init__(self, account_id, channel_id):
        self.account_id, self.channel_id = account_id, channel_id
        self.connected = False
        self.calls = []
        FakeViewer.made.append(self)

    def open(self):
        self.connected = True
        self.calls.append("open")

    def keep_alive(self):
        self.calls.append("keep_alive")

    def watched_a_minute(self, livestream_id):
        self.calls.append(("minute", livestream_id))

    def close(self):
        self.connected = False
        self.calls.append("close")


class LightWorkerTests(unittest.TestCase):
    def setUp(self):
        FakeViewer.made = []
        patches = [mock.patch.object(light_worker, "KickViewer", FakeViewer),
                   mock.patch.object(api, "kick_channel_info", return_value=LIVE)]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def worker(self):
        worker = LightStreamWorker("https://kick.com/streamer", 30, account_id="a")
        worker._open_stream()
        return worker

    def test_opens_the_viewer_for_the_channel_without_chrome(self):
        worker = self.worker()
        viewer = FakeViewer.made[-1]
        self.assertEqual((viewer.account_id, viewer.channel_id), ("a", 77))
        self.assertIsNone(worker.driver)
        self.assertTrue(worker.ensure_player_state())
        self.assertFalse(worker.show_on_screen(True, 0))

    def test_keeps_alive_and_reports_each_minute_while_live(self):
        worker = self.worker()
        viewer = FakeViewer.made[-1]
        worker._last_live_value = True
        worker._next_keep_alive = worker._next_minute = 0  # both due
        worker._between_checks()
        self.assertIn("keep_alive", viewer.calls)
        self.assertIn(("minute", 9001), viewer.calls)
        worker._last_live_value = False  # offline: no minute report
        worker._next_minute = 0
        viewer.calls.clear()
        worker._between_checks()
        self.assertNotIn(("minute", 9001), viewer.calls)

    def test_counts_only_while_connected_and_live(self):
        worker = self.worker()
        worker._record_playback_interval(10, True, worker.ensure_player_state())
        self.assertEqual(worker.elapsed_seconds, 10)
        FakeViewer.made[-1].connected = False
        worker._record_playback_interval(10, True, worker.ensure_player_state())
        self.assertEqual(worker.elapsed_seconds, 10)

    def test_reconnects_then_gives_up(self):
        worker = self.worker()
        worker.stop_event.wait = mock.Mock()  # no real waiting between reconnects
        with mock.patch.object(FakeViewer, "open", side_effect=kick_viewer.ViewerError("refused")):
            for _ in range(light_worker.RECONNECTS_BEFORE_GIVING_UP):
                worker._viewer.connected = False
                worker._between_checks()  # logs and retries
            with self.assertRaises(kick_viewer.ViewerError):
                worker._between_checks()

    def test_stop_closes_the_viewer(self):
        worker = self.worker()
        viewer = FakeViewer.made[-1]
        worker.stop()
        self.assertIn("close", viewer.calls)


class ChoosingThePlayerTests(unittest.TestCase):
    def backend(self, light=True):
        backend = backend_with([drop("gta")])
        backend.config.light_mode = light
        return backend

    def test_light_needs_setting_library_kick_url_and_login(self):
        backend = self.backend()
        with mock.patch.object(kick_viewer, "available", return_value=True), \
                mock.patch.object(kick_viewer, "_account_session", return_value=("tok", "")):
            self.assertTrue(backend._light_mode_for("https://kick.com/x", "a"))
            self.assertFalse(backend._light_mode_for("http://127.0.0.1:5000/x", "a"))
            self.assertIsInstance(backend._new_player("https://kick.com/x", 5, account_id="a", profile_dir="p"),
                                  LightStreamWorker)
            backend.config.light_mode = False
            self.assertFalse(backend._light_mode_for("https://kick.com/x", "a"))
            self.assertNotIsInstance(backend._new_player("https://kick.com/x", 5, account_id="a"), LightStreamWorker)
        with mock.patch.object(kick_viewer, "available", return_value=False):
            self.assertFalse(self.backend()._light_mode_for("https://kick.com/x", "a"))
        with mock.patch.object(kick_viewer, "available", return_value=True), \
                mock.patch.object(kick_viewer, "_account_session", return_value=("", "")):
            self.assertFalse(self.backend()._light_mode_for("https://kick.com/x", "a"))  # no saved login

    def test_kick_not_counting_switches_the_drop_to_chrome(self):
        backend = self.backend()
        worker = mock.Mock(light=True, switch_to_chrome=False)
        item = backend.config.items[0]
        self.assertTrue(backend._fall_back_to_chrome(item, worker))
        self.assertTrue(worker.switch_to_chrome)
        self.assertFalse(backend._fall_back_to_chrome(item, worker))  # once
        self.assertFalse(backend._fall_back_to_chrome(item, mock.Mock(light=False, switch_to_chrome=False)))
        with mock.patch.object(kick_viewer, "available", return_value=True), \
                mock.patch.object(kick_viewer, "_account_session", return_value=("tok", "")):
            self.assertFalse(backend._light_mode_for("https://kick.com/gta", "a", "gta"))  # stays on Chrome

    def test_finished_light_player_restarts_the_same_drop(self):
        backend = self.backend()
        backend._commit_worker_elapsed = mock.Mock()
        backend.workers["gta"] = SimpleNamespace(switch_to_chrome=True)
        backend._on_worker_finish("gta", 120, False)
        self.assertEqual(("start_item", "gta"), backend._actions.get_nowait())
        self.assertNotIn("gta", backend.workers)


class SettingTests(unittest.TestCase):
    def test_light_mode_is_on_by_default(self):
        import tempfile
        from core import config as config_module
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "config.json")
            with mock.patch.object(config_module, "CONFIG_FILE", path):
                self.assertTrue(config_module.Config().light_mode)
                cfg = config_module.Config()
                cfg.light_mode = False
                cfg.save()
                self.assertFalse(config_module.Config().light_mode)

    def test_chrome_player_keeps_its_hook(self):
        self.assertIsNone(StreamWorker("https://kick.com/x", 1)._between_checks())


if __name__ == "__main__":
    unittest.main()
