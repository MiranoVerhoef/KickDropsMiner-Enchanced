"""Discord and Pushover notifications."""
import unittest
import urllib.parse
from types import SimpleNamespace
from unittest import mock

from core import notify


class NotifyTests(unittest.TestCase):
    def config(self, **values):
        return SimpleNamespace(**{"discord_webhook": "", "pushover_user": "", "pushover_token": "", **values})

    def test_only_discord_webhooks_count(self):
        self.assertTrue(notify.is_discord_webhook("https://discord.com/api/webhooks/1/abc"))
        self.assertFalse(notify.is_discord_webhook("https://evil.example/api/webhooks/1/abc"))
        self.assertFalse(notify.is_discord_webhook("http://discord.com/api/webhooks/1/abc"))

    def test_nothing_set_sends_nothing(self):
        with mock.patch.object(notify, "_post") as post:
            self.assertEqual({}, notify.send_all(self.config(), "t", "m", wait=True))
        post.assert_not_called()

    def test_discord_and_pushover(self):
        cfg = self.config(discord_webhook="https://discord.com/api/webhooks/1/abc", pushover_user="u1", pushover_token="t1")
        with mock.patch.object(notify, "_post", return_value=200) as post:
            results = notify.send_all(cfg, "Case claimed", "Weekly case", wait=True)
        self.assertEqual({"Discord": "", "Pushover": ""}, results)
        calls = {c.args[0]: c.args for c in post.call_args_list}
        self.assertIn(b"Case claimed", calls["https://discord.com/api/webhooks/1/abc"][1])
        sent = urllib.parse.parse_qs(calls[notify.PUSHOVER_URL][1].decode())
        self.assertEqual(["u1"], sent["user"])
        self.assertEqual(["t1"], sent["token"])

    def test_failure_is_reported_not_raised(self):
        cfg = self.config(pushover_user="u", pushover_token="t")
        with mock.patch.object(notify, "_post", side_effect=OSError("offline")):
            results = notify.send_all(cfg, "t", "m", wait=True)
        self.assertIn("offline", results["Pushover"])

    def test_keys_never_go_back_to_the_screen(self):
        import inspect
        from core.winui_service import WinUIBackend
        source = inspect.getsource(WinUIBackend.state)
        for key in ('"discord_webhook":', '"pushover_user":', '"pushover_token":'):
            self.assertNotIn(key, source)
        self.assertIn('"discord_set":', source)

    def test_masked_shows_only_three_characters(self):
        self.assertEqual("uQi***", notify.masked("uQiRzpo4DXghDmr9QzzfQu1LdGYZ"))
        self.assertEqual("139***", notify.masked("https://discord.com/api/webhooks/1390000000/abcdefSECRET"))
        self.assertEqual("", notify.masked(""))

if __name__ == "__main__":
    unittest.main()
