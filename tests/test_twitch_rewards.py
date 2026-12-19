"""Channel point rewards on the Points page and "tell me when I have enough"."""
import threading
import unittest

from core.service.twitch import TwitchMixin
from core.twitch import client as tw


class FakeConfig:
    def __init__(self):
        self.twitch_reward_alerts = []
        self.notify_twitch = True
        self.saved = 0

    def save(self):
        self.saved += 1


class Backend(TwitchMixin):
    def __init__(self):
        self.config = FakeConfig()
        self._lock = threading.RLock()
        self.logs, self.notes = [], []

    def _log(self, message, drop=None, creator=None, platform=None):
        self.logs.append(message)

    def _notify(self, title, message, event=None, platform="kick"):
        self.notes.append((title, message, event, platform))


class RewardAlertTests(unittest.TestCase):
    def test_alert_fires_once_and_again_after_dipping_under(self):
        b = Backend()
        b.twitch_reward_alert({"account": "me", "channel": "shroud", "reward_id": "r1", "title": "Pick my loadout",
                               "cost": 1000, "balance": 400})
        b._check_reward_alerts("me", "shroud", 900)
        self.assertEqual([], b.notes)
        b._check_reward_alerts("me", "shroud", 1000)
        b._check_reward_alerts("me", "shroud", 1200)
        self.assertEqual(1, len(b.notes))
        self.assertEqual(("Enough points", "points_goal", "twitch"), (b.notes[0][0], b.notes[0][2], b.notes[0][3]))
        self.assertIn("enough for Pick my loadout (1,000)", b.notes[0][1])
        b._check_reward_alerts("me", "shroud", 100)  # spent it
        b._check_reward_alerts("me", "shroud", 1000)
        self.assertEqual(2, len(b.notes))
        b._check_reward_alerts("me", "other", 5000)  # another channel's balance doesn't count
        self.assertEqual(2, len(b.notes))

    def test_no_message_when_already_enough_and_alert_can_be_removed(self):
        b = Backend()
        b.twitch_reward_alert({"account": "me", "channel": "shroud", "reward_id": "r1", "cost": 100, "balance": 500})
        b._check_reward_alerts("me", "shroud", 600)
        self.assertEqual([], b.notes)
        result = b.twitch_reward_alert({"account": "me", "channel": "shroud", "reward_id": "r1", "on": False})
        self.assertEqual([], result["alerts"])
        self.assertEqual([], b.config.twitch_reward_alerts)


class ChannelRewardsTests(unittest.TestCase):
    def test_parses_custom_and_twitch_rewards(self):
        client = tw.TwitchClient.__new__(tw.TwitchClient)
        client.gql = lambda name, variables=None: {"community": {"channel": {
            "self": {"communityPoints": {"balance": 4200}},
            "communityPointsSettings": {"isEnabled": True, "name": "Shrouds", "automaticRewards": [
                {"type": "SEND_HIGHLIGHTED_MESSAGE", "cost": None, "defaultCost": 100, "isEnabled": True},
                {"type": "CELEBRATION", "cost": None, "defaultCost": 0, "isEnabled": True},
                {"type": "RANDOM_SUB_EMOTE_UNLOCK", "cost": 320, "defaultCost": 320, "isEnabled": False}],
                "customRewards": [
                    {"id": "a", "title": "Loadout", "cost": 75000, "isEnabled": True, "isPaused": False, "isInStock": True,
                     "pricingType": "POINTS", "image": None, "defaultImage": {"url2x": "https://x.test/d.png"}},
                    {"id": "b", "title": "Hidden", "cost": 10, "isEnabled": False},
                    {"id": "c", "title": "Gift sub", "cost": 200000, "isEnabled": True, "isInStock": False, "pricingType": "POINTS"}]}}}}
        found = client.channel_rewards("shroud")
        self.assertEqual((True, "Shrouds", 4200), (found["enabled"], found["name"], found["balance"]))
        self.assertEqual([("Highlight my message", 100), ("Loadout", 75000), ("Gift sub", 200000)],
                         [(r["title"], r["cost"]) for r in found["rewards"]])
        self.assertEqual("https://x.test/d.png", found["rewards"][1]["image"])
        self.assertTrue(found["rewards"][2]["sold_out"])
        self.assertFalse(found["rewards"][2]["available"])


if __name__ == "__main__":
    unittest.main()
