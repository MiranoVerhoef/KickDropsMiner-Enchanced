"""2.7.0: notification routing, player alerts, Kick counting, will-it-finish, auto-add and export/import."""
import os
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import mock

from core import notify
from test_queue_priority import backend_with, drop


def iso(dt):
    return dt.isoformat().replace("+00:00", "Z")


class RoutingTests(unittest.TestCase):
    def test_every_event_is_on_until_switched_off(self):
        config = SimpleNamespace(notify_events={"queue_finished": {"discord": False}})
        table = notify.routes(config)
        self.assertEqual(set(notify.EVENTS), set(table))
        self.assertFalse(table["queue_finished"]["discord"])
        self.assertTrue(table["queue_finished"]["pushover"])
        self.assertTrue(notify.wants(config, "drop_claimed", "discord"))
        self.assertFalse(notify.wants(config, "queue_finished", "discord"))

    def test_send_all_skips_channels_switched_off_for_the_event(self):
        config = SimpleNamespace(discord_webhook="https://discord.com/api/webhooks/1/x", pushover_user="u",
                                 pushover_token="t", notify_events={"queue_finished": {"pushover": False}})
        with mock.patch.object(notify, "_post") as post:
            results = notify.send_all(config, "Queue finished", "done", wait=True, event="queue_finished")
        self.assertEqual(["Discord"], list(results))
        self.assertEqual(1, post.call_count)

    def test_in_app_notice_follows_the_table(self):
        backend = backend_with([])
        backend.config.notifications = True
        backend.config.notify_events = {"queue_finished": {"app": False}}
        backend.emit = mock.Mock()
        with mock.patch.object(notify, "queue"):
            backend._notify("Queue finished", "done", event="queue_finished")
            backend._notify("Drop claimed", "Rust", event="drop_claimed")
        self.assertEqual(["Kick · Drop claimed"], [c.args[0]["title"] for c in backend.emit.call_args_list])

    def test_a_platform_can_be_switched_off(self):
        backend = backend_with([])
        backend.config.notifications = True
        backend.config.notify_twitch = False
        backend.emit = mock.Mock()
        with mock.patch.object(notify, "queue") as queued:
            backend._notify("Drop claimed", "Hoodie", event="drop_claimed", platform="twitch")
            backend._notify("Drop claimed", "Rust", event="drop_claimed")
        self.assertEqual(["Kick · Drop claimed"], [c.args[0]["title"] for c in backend.emit.call_args_list])
        self.assertEqual(1, queued.call_count)

    def test_messages_sent_close_together_go_out_as_one(self):
        sent = []
        config = mock.Mock(notify_events={}, notify_batch_seconds=60)
        with mock.patch.object(notify, "channels", return_value=[("Pushover", lambda t, m: sent.append((t, m)))]), \
                mock.patch.object(notify.threading, "Timer") as timer:
            notify.queue(config, "Kick · Drop claimed", "Rust")
            notify.queue(config, "Twitch · Started watching", "Oilrats")
            self.assertEqual(1, timer.call_count)
            notify._flush("Pushover")
        self.assertEqual([("StreamDrop Miner: 2 updates",
                           "• Kick · Drop claimed: Rust\n• Twitch · Started watching: Oilrats")], sent)


class WatchStartedTests(unittest.TestCase):
    def test_notifies_once_per_streamer(self):
        backend = backend_with([drop("rust")])
        backend._notify = mock.Mock()
        backend._drop_title_for_item = lambda item: "Rustmas 2026"
        item = backend.config.items[0]
        backend._notify_watch_started(item)
        backend._notify_watch_started(item)  # the same stream started again
        self.assertEqual(1, backend._notify.call_count)
        self.assertEqual(("Started watching", "Watching rust for Rustmas 2026"), backend._notify.call_args.args)
        self.assertEqual("watch_started", backend._notify.call_args.kwargs["event"])
        item["url"] = "https://kick.com/otherstreamer"
        backend._notify_watch_started(item)
        self.assertEqual(2, backend._notify.call_count)


class PlayerAlertTests(unittest.TestCase):
    def test_second_failed_start_in_a_row_alerts_once(self):
        backend = backend_with([drop("rust")])
        backend._notify = mock.Mock()
        backend._drop_title_for_item = lambda item: "Rustmas"
        worker = SimpleNamespace(error="Could not start Chrome")
        item = backend.config.items[0]
        backend._track_player_failure(item, worker, 0)
        backend._notify.assert_not_called()
        backend._track_player_failure(item, worker, 0)
        backend._notify.assert_called_once()
        self.assertEqual("player_problem", backend._notify.call_args.kwargs["event"])
        backend._track_player_failure(item, worker, 0)
        backend._notify.assert_called_once()

    def test_watching_resets_the_count(self):
        backend = backend_with([drop("rust")])
        backend._notify = mock.Mock()
        item = backend.config.items[0]
        backend._track_player_failure(item, SimpleNamespace(error="x"), 0)
        backend._track_player_failure(item, SimpleNamespace(error=None), 120)
        backend._track_player_failure(item, SimpleNamespace(error="x"), 0)
        backend._notify.assert_not_called()


class KickCountingTests(unittest.TestCase):
    def setUp(self):
        self.backend = backend_with([drop("rust")])
        self.backend._notify = mock.Mock()
        self.backend._drop_title_for_item = lambda item: "Rustmas"
        self.item = self.backend.config.items[0]

    def feed(self, samples):
        clock = [0.0]
        with mock.patch("time.time", side_effect=lambda: clock[0]):
            for minute, kick_minutes, watched_minutes in samples:
                clock[0] = 1_000_000 + minute * 60
                self.backend._record_kick_progress(self.item, kick_minutes * 60,
                                                   SimpleNamespace(elapsed_seconds=watched_minutes * 60))
            return self.backend._kick_counted_last_hour("rust")

    def test_counted_minutes_in_the_last_hour(self):
        counted = self.feed([(0, 100, 0), (5, 105, 5), (10, 110, 10)])
        self.assertEqual(10, counted)
        self.backend._notify.assert_not_called()

    def test_alert_when_kick_stands_still_while_watching(self):
        self.feed([(0, 100, 0), (5, 100, 5), (10, 100, 10), (16, 100, 16), (21, 100, 21)])
        self.backend._notify.assert_called_once()
        self.assertEqual("Kick isn't counting", self.backend._notify.call_args.args[0])


class FinishEstimateTests(unittest.TestCase):
    def backend(self, items):
        backend = backend_with(items)
        backend._saved_seconds = lambda item: int(item.get("watched_seconds", 0))
        return backend

    def test_drop_behind_a_long_one_cannot_finish_but_could_when_moved_up(self):
        now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
        backend = self.backend([
            drop("gta", minutes=15000, watched_seconds=0),
            drop("rust", minutes=360, campaign_ends_at=iso(now + timedelta(hours=10))),
        ])
        estimates = backend._finish_estimates(now)
        self.assertTrue(estimates["rust"]["wont_finish"])
        self.assertTrue(estimates["rust"]["in_time_if_moved_up"])
        self.assertIn("move it up", estimates["rust"]["note"])

    def test_drop_that_fits_gets_a_finish_time(self):
        now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
        backend = self.backend([drop("rust", minutes=60, campaign_ends_at=iso(now + timedelta(hours=10)))])
        self.assertFalse(backend._finish_estimates(now)["rust"]["wont_finish"])

    def test_not_enough_time_even_alone(self):
        now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
        backend = self.backend([drop("rust", minutes=600, campaign_ends_at=iso(now + timedelta(hours=2)))])
        estimate = backend._finish_estimates(now)["rust"]
        self.assertTrue(estimate["wont_finish"])
        self.assertFalse(estimate["in_time_if_moved_up"])


class UpcomingTests(unittest.TestCase):
    def test_drop_that_has_not_started_is_upcoming_with_its_start(self):
        now = datetime.now(timezone.utc)
        backend = backend_with([
            drop("later", campaign_starts_at=iso(now + timedelta(days=3, hours=4, minutes=5))),
            drop("soon", campaign_starts_at=iso(now + timedelta(minutes=42, seconds=30))),
            drop("running", campaign_starts_at=iso(now - timedelta(hours=1))),
            drop("manual", is_manual_link=True, campaign_starts_at=iso(now + timedelta(days=1))),
        ])
        later, soon, running, manual = backend.config.items
        self.assertEqual("Upcoming", backend._item_status(later, None))
        self.assertIn("(in 3d 4h)", backend._starts_note(later, now))
        self.assertTrue(backend._starts_note(later, now).startswith("Starts "))
        self.assertIn("(in 42m)", backend._starts_note(soon, now))
        self.assertEqual("Queued", backend._item_status(running, None))
        self.assertEqual("", backend._starts_note(running, now))
        self.assertEqual("Queued", backend._item_status(manual, None))
        self.assertEqual("Watching", backend._item_status(later, object()))


class AutoAddTests(unittest.TestCase):
    def test_adds_new_drops_of_chosen_games_once(self):
        backend = backend_with([])
        backend.config.accounts = [{"id": "a"}]
        backend.config.auto_add_games = ["Rust"]
        backend.config.auto_add_account = ""
        backend.config.auto_added_ids = []
        backend._notify = mock.Mock()
        backend._sync_after_add = mock.Mock()
        backend._account_name = lambda account_id: "MrSnuggle"
        added = []
        backend._add_or_update_campaign = lambda campaign, account: added.append((campaign["id"], account)) or True
        campaigns = [
            {"id": "rustmas", "name": "Rustmas", "game": "Rust"},
            {"id": "gta", "name": "Sunset", "game": "Grand Theft Auto VI"},
            {"id": "old", "name": "Old", "game": "rust", "ends_at": "2000-01-01T00:00:00Z"},
        ]
        self.assertEqual(1, backend._auto_add_drops(campaigns))
        self.assertEqual([("rustmas", "a")], added)
        # A drop added once (and maybe removed by the user since) is not added again.
        self.assertEqual(0, backend._auto_add_drops(campaigns))
        backend._notify.assert_called_once()


class TransferTests(unittest.TestCase):
    def test_export_then_import_into_an_empty_install(self):
        from core.service import transfer
        with tempfile.TemporaryDirectory() as source_dir, tempfile.TemporaryDirectory() as target_dir:
            source = backend_with([drop("rust", campaign_id="c1", account_id="a")])
            source.config.accounts = [{"id": "a", "name": "MrSnuggle"}]
            source.config.discord_webhook = "https://discord.com/api/webhooks/1/x"
            os.makedirs(os.path.join(source_dir, "accounts", "a"))
            with open(os.path.join(source_dir, "accounts", "a", "kick.com.json"), "w") as f:
                f.write('[{"name": "session_token", "value": "tok"}]')
            with mock.patch.object(transfer, "COOKIES_DIR", source_dir):
                bundle = source.export_data()["data"]
            self.assertEqual("tok", bundle["cookies"]["a"]["kick.com.json"][0]["value"])

            target = backend_with([])
            target.config.default_account_id = None
            target.config.discord_webhook = ""
            target._cookie_status_cache = {}
            target._check_accounts = mock.Mock()
            with mock.patch.object(transfer, "COOKIES_DIR", target_dir):
                result = target.import_data({"data": bundle})
            self.assertTrue(result["ok"])
            self.assertEqual(["a"], [a["id"] for a in target.config.accounts])
            self.assertEqual(["rust"], [i["id"] for i in target.config.items])
            self.assertEqual("https://discord.com/api/webhooks/1/x", target.config.discord_webhook)
            self.assertTrue(os.path.exists(os.path.join(target_dir, "accounts", "a", "kick.com.json")))
            # Importing again adds nothing twice.
            with mock.patch.object(transfer, "COOKIES_DIR", target_dir):
                again = target.import_data({"data": bundle})
            self.assertEqual((0, 0), (again["imported_accounts"], again["imported_items"]))

    def test_refuses_other_files(self):
        backend = backend_with([])
        self.assertFalse(backend.import_data({"data": "{\"hello\": 1}"})["ok"])
        self.assertFalse(backend.import_data({"data": "not json"})["ok"])


if __name__ == "__main__":
    unittest.main()
