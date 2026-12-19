"""Importing the old Twitch Channel Points Miner folder (zip) and the Points / Subscriptions pages."""
import io
import json
import os
import tempfile
import time
import unittest
import zipfile
from unittest.mock import patch

import core.service.drop_history as drop_history
import core.service.points as points
from core.twitch import importer
from test_stability import make_backend
from core.config import BET_DEFAULTS

NOW_MS = int(time.time() * 1000)
HOUR = 3_600_000

RUN_PY = """
import logging
from TwitchChannelPointsMiner import TwitchChannelPointsMiner
from TwitchChannelPointsMiner.classes.Chat import ChatPresence
from TwitchChannelPointsMiner.classes.entities.Bet import Strategy, BetSettings, DelayMode
from TwitchChannelPointsMiner.classes.entities.Streamer import Streamer, StreamerSettings
import os
os.system("echo this must never run")
twitch_miner = TwitchChannelPointsMiner(
    username="MiranoV",
    password="secret",
    streamer_settings=StreamerSettings(
        make_predictions=True, follow_raid=False, claim_drops=True, claim_moments=True,
        watch_streak=True, chat=ChatPresence.ONLINE, points_limit=50_000,
        bet=BetSettings(strategy=Strategy.PERCENTAGE, percentage=7, max_points=25_000,
                        stealth_mode=False, delay_mode=DelayMode.FROM_END, delay=6)))
twitch_miner.mine(["shroud", Streamer("enardo")], followers=True)
"""

LOG = "\n".join([
    "18/12/26 11:46:01 - INFO - [set_online]:  🥳  Streamer(username=hjune, channel_id=1, channel_points=516.89k) is Online!",
    "18/12/26 11:46:22 - INFO - [update_gift_sub]:  🎁  [miranov] Tier-1 Gift Sub from Mantax69 for MikaRS, "
    "ends at 2026-12-25 19:50:00+01:00 (in 7 days)",
    # logged again on the next start: still one gift sub, first time kept
    "19/12/26 08:00:00 - INFO - [update_gift_sub]:  🎁  [miranov] Tier-1 Gift Sub from Mantax69 for MikaRS, "
    "ends at 2026-12-25 19:50:00+01:00 (in 6 days)",
    "17/12/26 10:00:00 - INFO - [update_gift_sub]:  🎁  [miranov] Tier-2 Gift Sub from Anonymous for hjune, "
    "ends at 2027-01-16 10:00:00+00:00 (in 30 days)",
    "16/12/26 09:00:00 - INFO - [claim_drop]:  📦  Claim Drop(id=d-1, name=Rivals Drop, benefit=Cool Spray, "
    "minutes_required=60, has_preconditions_met=True, current_minutes_watched=60, percentage_progress=100%, "
    "drop_instance_id=x, is_claimed=False)",
])


def analytics(*points_, notes=()):
    return json.dumps({
        "series": [{"x": x, "y": y, "z": z} for x, y, z in points_],
        "annotations": [{"x": x, "borderColor": c, "label": {"style": {}, "text": t}} for x, c, t in notes],
    })


def make_zip(files, root="TwitchFarmer/"):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, text in files.items():
            archive.writestr(root + name, text)
    return buffer.getvalue()


SAMPLE = {
    "run.py": RUN_PY,
    "analytics/miranov/shroud.json": analytics((NOW_MS - 50 * HOUR, 2_500_000, "Watch"),
                                               (NOW_MS - 1000, 2_510_000, "Watch Streak"),
                                               notes=[(NOW_MS - 1000, "#45c1ff", "+450 - Watch Streak")]),
    "analytics/miranov/enardo.json": analytics((NOW_MS - 30 * HOUR, 556_000, "Claim")),
    "logs/miranov.log": LOG,
    "logs/miranov.log.2026-12-15": "",
    "cookies/miranov.pkl": "never read",
    "../evil.json": "{}",
}


class ImporterTests(unittest.TestCase):
    def test_reads_known_files_only_inside_one_folder(self):
        found = importer.read_zip(io.BytesIO(make_zip(SAMPLE)))
        self.assertEqual({("miranov", "shroud"), ("miranov", "enardo")}, set(found["analytics"]))
        self.assertEqual(["miranov"], list(found["logs"]))
        self.assertIn("TwitchChannelPointsMiner(", found["run_py"])

    def test_big_debug_log_is_streamed_and_filtered(self):
        noise = "".join(f"18/12/26 11:00:00 - DEBUG - [post_gql_request]: Data: {os.urandom(240).hex()}\n" for _ in range(140_000))
        big = noise + LOG  # ~70 MB, over the per-file limit for other files
        found = importer.read_zip(io.BytesIO(make_zip({"logs/miranov.log": big})))
        text = "".join(found["logs"]["miranov"])
        self.assertLess(len(text), 10_000)
        subs, _ = importer.parse_logs("miranov", found["logs"]["miranov"])
        self.assertTrue(subs)

    def test_not_a_zip_or_empty(self):
        with self.assertRaises(importer.ImportError_):
            importer.read_zip(io.BytesIO(b"nope"))
        with self.assertRaises(importer.ImportError_):
            importer.read_zip(io.BytesIO(make_zip({"readme.txt": "hi"})))

    def test_run_py_is_parsed_not_run(self):
        with patch("os.system") as system:
            run = importer.parse_run_py(RUN_PY)
        system.assert_not_called()
        self.assertEqual("mirano" + "v", run["username"])
        self.assertEqual(False, run["streamer"]["follow_raid"])
        self.assertEqual("ONLINE", run["streamer"]["chat"])
        self.assertEqual(("PERCENTAGE", 7, 25000, False), (run["bet"]["strategy"], run["bet"]["percentage"],
                                                           run["bet"]["max_points"], run["bet"]["stealth_mode"]))
        self.assertEqual(["shroud", "enardo"], run["streamers"])
        self.assertTrue(run["followers"])

    def test_logs_give_gift_subs_once_and_drops(self):
        subs, drops = importer.parse_logs("miranov", [LOG])
        self.assertEqual(2, len(subs))
        mika = next(s for s in subs if s["channel"] == "MikaRS")
        self.assertEqual(("Tier 1", "Mantax69", "2026-12-25T18:50:00+00:00"),
                         (mika["tier"], mika["gifter"], mika["ends_at"]))
        self.assertTrue(mika["received_at"].startswith("2026-12-18"))
        self.assertEqual("", next(s for s in subs if s["channel"] == "hjune")["gifter"])
        self.assertEqual([("Cool Spray", "Rivals Drop", "twitch")],
                         [(d["reward"], d["campaign"], d["platform"]) for d in drops])

    def test_analytics_markers(self):
        series, events = importer.parse_analytics(json.loads(SAMPLE["analytics/miranov/shroud.json"]))
        self.assertEqual(2_510_000, series[-1][1])
        self.assertEqual("streak", events[0][1])


class PointsBackendTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        root = self.folder.name
        for module, name, path in ((points, "POINTS_DIR", os.path.join(root, "points")),
                                   (points, "SUBSCRIPTIONS_FILE", os.path.join(root, "subs.json")),
                                   (points, "IMPORT_STATE_FILE", os.path.join(root, "import_state.json")),
                                   (drop_history, "DROP_HISTORY_FILE", os.path.join(root, "drops.json"))):
            patcher = patch.object(module, name, path)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.backend = make_backend([])
        self.backend._drop_history, self.backend._drop_history_filled = [], set()
        self.backend.config.twitch_bet = dict(BET_DEFAULTS)
        self.events = []
        self.backend.emit = self.events.append
        self.backend._log = lambda *a, **k: None

    def test_import_merges_and_is_repeatable(self):
        summary = self.backend.import_twitch_zip(io.BytesIO(make_zip(SAMPLE)))
        self.assertEqual((2, 3, 2, 1), (summary["channels"], summary["points"], summary["subscriptions"],
                                        summary["drops"]))
        self.assertFalse(self.backend.config.twitch_follow_raids)
        self.assertEqual(7, self.backend.config.twitch_bet["percentage"])
        self.backend.config.twitch_follow_raids = True  # changed here after the first import
        again = self.backend.import_twitch_zip(io.BytesIO(make_zip(SAMPLE)))
        self.assertEqual((0, 0, 0), (again["points"], again["subscriptions"], again["drops"]))
        self.assertEqual([], again["settings"])
        self.assertIn("nothing new", again["text"])
        self.assertTrue(self.backend.config.twitch_follow_raids)
        # a later zip with more history only adds the delta
        later = dict(SAMPLE)
        later["analytics/miranov/shroud.json"] = analytics((NOW_MS - 50 * HOUR, 2_500_000, "Watch"),
                                                           (NOW_MS - 1000, 2_510_000, "Watch Streak"),
                                                           (NOW_MS - 500, 2_510_050, "Watch"),
                                                           notes=[(NOW_MS - 1000, "#45c1ff", "+450 - Watch Streak")])
        delta = self.backend.import_twitch_zip(io.BytesIO(make_zip(later)))
        self.assertEqual((1, 0), (delta["points"], delta["events"]))
        self.assertTrue(self.backend.config.twitch_follow_raids)

        overview = self.backend.points_overview({"days": 30})
        self.assertEqual(["shroud", "enardo"], [c["channel"] for c in overview["channels"]])
        self.assertEqual(2_510_050 + 556_000, overview["total"])
        self.assertTrue(overview["chart"])
        channel = self.backend.points_channel({"account": "miranov", "channel": "shroud", "days": 0})
        self.assertEqual(3, len(channel["series"]))
        self.assertEqual("streak", channel["events"][0][1])

        subs = self.backend.subscriptions()["subscriptions"]
        self.assertEqual(2, len(subs))
        self.assertEqual("twitch", self.backend.drop_history()["history"][0]["platform"])

    def test_web_import_needs_a_zip(self):
        self.assertFalse(self.backend.twitch_import({})["ok"])
        self.assertFalse(self.backend.twitch_import({"path": os.path.join(self.folder.name, "missing.zip")})["ok"])


if __name__ == "__main__":
    unittest.main()


class AliasMergeTests(unittest.TestCase):
    def test_imported_label_merges_into_signed_in_account(self):
        import tempfile
        from unittest import mock
        from core.service import points as pts
        tmp = tempfile.mkdtemp()
        with mock.patch.object(pts, "POINTS_DIR", os.path.join(tmp, "p")), \
             mock.patch.object(pts, "SUBSCRIPTIONS_FILE", os.path.join(tmp, "s.json")), \
             mock.patch.object(pts, "IMPORT_STATE_FILE", os.path.join(tmp, "i.json")):
            svc = pts.PointsMixin()
            svc.config = type("C", (), {"twitch_accounts": [{"login": "dutchsnuggie"}]})()
            svc._log = lambda *a, **k: None
            svc.emit = lambda *a: None
            for ch, bal in (("shroud", 2_510_000), ("mikars", 1_350_000), ("b0aty", 1_310_000), ("eslcs", 4_440_000)):
                svc._write_points("miranov", ch, [[1, bal - 100, "Watch"], [2, bal, "Watch"]], [[1, "win", "WIN"]])
            for ch, bal in (("shroud", 2_510_000), ("mikars", 1_350_050), ("b0aty", 1_310_000)):
                svc._write_points("dutchsnuggie", ch, [[3, bal, "Watch"]], [])
            sub = {"platform": "twitch", "kind": "gift", "channel": "MikaRS", "received_at": "2026-12-18"}
            svc._save_subscriptions([dict(sub, account="miranov", key="twitch|miranov|mikars|2026-12-25T18:50"),
                                     dict(sub, account="dutchsnuggie", received_at="",
                                          key="twitch|dutchsnuggie|mikars|2026-12-25T18:50")])
            self.assertEqual(["miranov"], svc._twitch_find_alias("dutchsnuggie"))
            self.assertEqual({"dutchsnuggie"}, {a for a, _ in svc._points_channels()})
            series, events = svc._read_points("dutchsnuggie", "shroud")
            self.assertEqual([1, 2, 3], [p[0] for p in series])
            self.assertEqual(1, len(events))
            self.assertTrue(svc._read_points("dutchsnuggie", "eslcs")[0])
            subs = svc._load_subscriptions()
            self.assertEqual(1, len(subs))
            self.assertEqual("2026-12-18", subs[0]["received_at"])
            self.assertEqual({"miranov": "dutchsnuggie"}, svc._import_aliases())

    def test_different_account_is_left_alone(self):
        import tempfile
        from unittest import mock
        from core.service import points as pts
        tmp = tempfile.mkdtemp()
        with mock.patch.object(pts, "POINTS_DIR", os.path.join(tmp, "p")), \
             mock.patch.object(pts, "IMPORT_STATE_FILE", os.path.join(tmp, "i.json")):
            svc = pts.PointsMixin()
            svc.config = type("C", (), {"twitch_accounts": [{"login": "a"}]})()
            logged = []
            svc._log = lambda *a, **k: logged.append(a[0])
            for ch in ("x", "y", "z"):
                svc._write_points("a", ch, [[1, 1000, "Watch"]], [])
                svc._write_points("b", ch, [[1, 90_000, "Watch"]], [])
            self.assertEqual([], svc._twitch_find_alias("a"))
            self.assertIn("balances match on 0 of 3", logged[0])


class KickSubsTests(unittest.TestCase):
    def test_gift_and_own_sub_are_read(self):
        from core.service.kick_subs import parse_kick_subscriptions
        payload = {"data": [
            {"id": 7, "channel": {"slug": "xqc", "user": {"username": "xQc"}}, "expires_at": "2026-12-30T10:00:00Z",
             "gifter": {"username": "Mantax69"}, "created_at": "2026-11-30T10:00:00Z", "tier": 1},
            {"id": 8, "channel": {"slug": "adin"}, "renews_at": "2027-01-05 12:00:00", "auto_renew": True},
            {"id": 9, "channel": {}, "expires_at": "2026-12-30T10:00:00Z"},
        ]}
        gift, own = parse_kick_subscriptions(payload, "mrsnuggle")
        self.assertEqual(("gift", "xQc", "Mantax69", "Tier 1", "kick|mrsnuggle|xqc|2026-12-30T10:00"),
                         (gift["kind"], gift["channel"], gift["gifter"], gift["tier"], gift["key"]))
        self.assertEqual(("paid", "adin", "2027-01-05T12:00:00+00:00", True, "kick|mrsnuggle|adin|paid|8"),
                         (own["kind"], own["channel"], own["ends_at"], own["renews"], own["key"]))

    def test_unknown_shapes_give_nothing(self):
        from core.service.kick_subs import parse_kick_subscriptions
        self.assertEqual([], parse_kick_subscriptions({"message": "x"}, "a"))
        self.assertEqual([], parse_kick_subscriptions(None, "a"))

