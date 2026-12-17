import json
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import core.config as config_module
import core.winui_service as service_module
from backend_patch import patch_backend
from core.config import Config
from core.winui_service import WinUIBackend
from core.worker import StreamWorker


class ConfigIdentityTests(unittest.TestCase):
    def test_new_and_migrated_items_keep_stable_ids(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = os.path.join(temp_dir, "config.json")
            with open(config_path, "w", encoding="utf-8") as file:
                json.dump({"items": [{"url": "https://kick.com/example", "minutes": 30}]}, file)

            with patch.object(config_module, "CONFIG_FILE", config_path):
                first = Config()
                migrated_id = first.items[0]["id"]
                first.add("https://kick.com/second", 15, is_manual_link=True)
                added_id = first.items[1]["id"]

                reloaded = Config()

            self.assertEqual(migrated_id, reloaded.items[0]["id"])
            self.assertEqual(added_id, reloaded.items[1]["id"])
            self.assertNotEqual(migrated_id, added_id)


class QueueBackendTests(unittest.TestCase):
    def setUp(self):
        self.backend = WinUIBackend.__new__(WinUIBackend)

    def test_item_lookup_survives_reordering(self):
        self.backend.config = SimpleNamespace(items=[{"id": "first"}, {"id": "active"}])
        self.assertEqual(1, self.backend._find_item_index("active"))

        self.backend.config.items.pop(0)

        self.assertEqual(0, self.backend._find_item_index("active"))

    def test_campaign_target_uses_actual_longest_reward(self):
        campaign = {"rewards": [{"required_units": 2}, {"required_units": 60}]}
        self.assertEqual(60, self.backend._campaign_minutes(campaign))
        self.assertEqual(120, self.backend._campaign_minutes({"rewards": []}))

    def test_available_channel_checks_every_campaign_creator(self):
        item = {
            "url": "https://kick.com/offline",
            "campaign_channels": [
                {"url": "https://kick.com/offline"},
                {"url": "https://kick.com/live"},
            ],
        }

        def status(url):
            return url.endswith("/live")

        with patch_backend("kick_live_status_by_api", side_effect=status):
            self.assertEqual("https://kick.com/live", self.backend._available_channel_url(item))

    def test_campaign_expiry_uses_utc_end_time(self):
        self.assertTrue(self.backend._campaign_has_ended({"ends_at": "2000-01-01T00:00:00Z"}))
        self.assertFalse(self.backend._campaign_has_ended({"ends_at": "2999-01-01T00:00:00Z"}))
        self.assertFalse(self.backend._campaign_has_ended({"ends_at": ""}))


class StreamTimingTests(unittest.TestCase):
    def test_only_confirmed_playback_advances_timer(self):
        worker = StreamWorker("https://kick.com/example", 1)

        worker._record_playback_interval(10, None, True)
        worker._record_playback_interval(10, True, False)
        self.assertEqual(0, worker.elapsed_seconds)

        worker._record_playback_interval(2.4, True, True)
        worker._record_playback_interval(0.7, True, True)
        self.assertEqual(3, worker.elapsed_seconds)


if __name__ == "__main__":
    unittest.main()
