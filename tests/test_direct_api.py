import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import api  # noqa: E402

CAMPAIGNS = {"data": [
    {"id": "c1", "name": "Channel drop", "status": "active", "category": {"id": 1, "name": "Rust", "slug": "rust"},
     "channels": [{"slug": "streamer", "user": {"username": "Streamer"}}], "rewards": []},
    {"id": "c2", "name": "Category drop", "status": "upcoming", "category": {"id": 2, "name": "GTA", "slug": "gta"},
     "channels": [], "rewards": []},
    {"id": "c3", "name": "Old drop", "status": "expired", "category": {}, "channels": [], "rewards": []},
]}
PROGRESS = {"data": [
    {"id": "c1", "name": "Channel drop", "progress_units": 120, "rewards": [
        {"id": "r1", "name": "Done", "required_units": 60, "progress": 1, "claimed": False},
        {"id": "r2", "name": "Claimed", "required_units": 60, "progress": 1, "claimed": True},
        {"id": "r3", "name": "Not yet", "required_units": 600, "progress": 0.2, "claimed": False},
    ]},
]}


def fake_api(answers):
    calls = []

    def request(url, method="GET", account_id=None, auth=False, body=None, timeout=15):
        calls.append((method, url, body))
        return answers.get((method, url), (404, None))
    return request, calls


class DirectApiTests(unittest.TestCase):
    def test_campaigns_come_from_the_api_without_chrome(self):
        request, _ = fake_api({("GET", api.DROPS_CAMPAIGNS_URL): (200, CAMPAIGNS)})
        with mock.patch.object(api, "kick_api_request", request), \
                mock.patch.object(api, "make_chrome_driver", side_effect=AssertionError("Chrome started")):
            result = api.fetch_drop_campaigns()
        self.assertIsNone(result["driver"])
        self.assertEqual([c["id"] for c in result["campaigns"]], ["c1", "c2"])
        self.assertEqual(result["campaigns"][0]["channels"][0]["url"], "https://kick.com/streamer")

    def test_refused_api_falls_back_to_chrome(self):
        request, _ = fake_api({("GET", api.DROPS_CAMPAIGNS_URL): (403, None)})
        with mock.patch.object(api, "kick_api_request", request), \
                mock.patch.object(api, "make_chrome_driver", side_effect=RuntimeError("chrome")) as chrome:
            result = api.fetch_drop_campaigns()
        chrome.assert_called_once()
        self.assertEqual(result["campaigns"], [])

    def test_progress_comes_from_the_api(self):
        request, _ = fake_api({("GET", api.DROPS_PROGRESS_URL): (200, PROGRESS)})
        with mock.patch.object(api, "kick_api_request", request), \
                mock.patch.object(api, "make_chrome_driver", side_effect=AssertionError("Chrome started")):
            result = api.fetch_drops_progress(account_id="a")
        self.assertEqual(result["progress"][0]["id"], "c1")

    def test_claimable_rewards(self):
        self.assertEqual([r["id"] for r in api.claimable_rewards(PROGRESS["data"][0])], ["r1"])

    def test_claim_posts_what_kicks_page_posts(self):
        request, calls = fake_api({
            ("GET", api.DROPS_PROGRESS_URL): (200, PROGRESS),
            ("POST", api.DROPS_CLAIM_URL): (200, {"message": "Success"}),
        })
        with mock.patch.object(api, "kick_api_request", request), \
                mock.patch.object(api, "make_chrome_driver", side_effect=AssertionError("Chrome started")):
            result = api.claim_available_drops(account_id="a")
        self.assertEqual(result["claimed"], 1)
        self.assertIn(("POST", api.DROPS_CLAIM_URL, {"reward_id": "r1", "campaign_id": "c1"}), calls)

    def test_failed_claim_falls_back_to_the_inventory_page(self):
        request, _ = fake_api({
            ("GET", api.DROPS_PROGRESS_URL): (200, PROGRESS),
            ("POST", api.DROPS_CLAIM_URL): (403, None),
        })
        with mock.patch.object(api, "kick_api_request", request), \
                mock.patch.object(api, "make_chrome_driver", side_effect=RuntimeError("chrome")) as chrome:
            api.claim_available_drops(account_id="a")
        chrome.assert_called_once()

    def test_reward_cases_through_the_api(self):
        challenges = {"data": [{"id": "x1", "status": "claimable", "title": "Daily case"}]}
        claim_url = f"{api.GAMIFICATION_CHALLENGES_URL}/x1/claim"
        request, calls = fake_api({
            ("GET", api.GAMIFICATION_CHALLENGES_URL): (200, challenges),
            ("POST", claim_url): (200, {"data": {"winner": None}}),
        })
        with mock.patch.object(api, "kick_api_request", request), \
                mock.patch.object(api, "make_chrome_driver", side_effect=AssertionError("Chrome started")):
            result = api.claim_reward_cases(account_id="a")
        self.assertTrue(result["ok"])
        self.assertEqual(len(result["claimed"]), 1)

    def test_no_saved_login_is_not_sent(self):
        with mock.patch.object(api, "_account_session", return_value=("", "")), \
                mock.patch.object(api.urllib.request, "urlopen", side_effect=AssertionError("request sent")):
            self.assertEqual(api.kick_api_request(api.DROPS_PROGRESS_URL, auth=True), (401, None))

    def test_login_check(self):
        with mock.patch.object(api, "_account_session", return_value=("tok", "")):
            with mock.patch.object(api, "kick_api_request", return_value=(200, {"data": []})):
                self.assertTrue(api.check_kick_login("a"))
            with mock.patch.object(api, "kick_api_request", return_value=(403, {"data": {"type": "Forbidden"}})):
                self.assertFalse(api.check_kick_login("a"))
            with mock.patch.object(api, "kick_api_request", return_value=(403, None)):  # Cloudflare page
                self.assertIsNone(api.check_kick_login("a"))
        with mock.patch.object(api, "_account_session", return_value=("", "")):
            self.assertFalse(api.check_kick_login("a"))

    def test_profile(self):
        answers = {
            f"{api.KICK_API}/gamification/streak": (200, {"data": {"current_streak": 6}}),
            f"{api.KICK_API}/gamification/user/level": (200, {"data": {"level": 24, "progress_xp": 1956, "xp_to_next_level": 157,
                                                                           "badge": {"image_url": "https://x/b.png"}}}),
        }
        with mock.patch.object(api, "kick_api_request", side_effect=lambda url, **kw: answers[url]):
            profile = api.fetch_kick_profile("a")
        self.assertEqual((profile["streak"], profile["level"], profile["level_badge"]), (6, 24, "https://x/b.png"))
        self.assertAlmostEqual(profile["level_progress"], 0.926, places=3)

    def test_stream_counts_for_campaign(self):
        channel = {"id": 5, "livestream": {"is_live": True, "categories": [{"id": 13}]}}
        with mock.patch.object(api, "kick_channel_info", return_value=channel):
            with mock.patch.object(api, "kick_api_request", return_value=(200, {"data": [{"id": "c1"}]})) as request:
                self.assertTrue(api.stream_counts_for_campaign("https://kick.com/x", "c1", "a"))
                self.assertIn("channel_id=5&category_id=13", request.call_args[0][0])
            with mock.patch.object(api, "kick_api_request", return_value=(200, {"data": []})):
                self.assertFalse(api.stream_counts_for_campaign("https://kick.com/x", "c1", "a"))
            with mock.patch.object(api, "kick_api_request", return_value=(0, None)):
                self.assertIsNone(api.stream_counts_for_campaign("https://kick.com/x", "c1", "a"))
        with mock.patch.object(api, "kick_channel_info", return_value={"id": 5, "livestream": None}):
            self.assertIsNone(api.stream_counts_for_campaign("https://kick.com/x", "c1", "a"))

    def test_half_finished_login_is_not_signed_in(self):
        from core import kick_login
        driver = mock.Mock()
        driver.get_cookies.return_value = [{"name": "session_token", "value": "123%7Cabc"}]
        with mock.patch.object(kick_login, "_token_works", return_value=False) as works:
            self.assertFalse(kick_login._signed_in(driver))
            works.assert_called_with("123|abc")
        with mock.patch.object(kick_login, "_token_works", return_value=True):
            self.assertTrue(kick_login._signed_in(driver))
        with mock.patch.object(kick_login, "_token_works", return_value=None):  # API unreachable: trust the cookie
            self.assertTrue(kick_login._signed_in(driver))
        driver.get_cookies.return_value = []
        self.assertFalse(kick_login._signed_in(driver))


class AccountNameTests(unittest.TestCase):
    def make_backend(self, accounts):
        from core.winui_service import WinUIBackend
        backend = WinUIBackend.__new__(WinUIBackend)
        backend.config = mock.Mock()
        backend.config.accounts = accounts
        backend._login_drivers = {"L": mock.Mock()}
        backend._login_users = {"L": "someone@example.com"}
        backend._log = mock.Mock()
        backend.state = mock.Mock(return_value={})
        backend._check_accounts = mock.Mock()
        return backend

    def test_username_from_kick_api(self):
        from core.service import accounts as winui_service  # finish_login lives there
        backend = self.make_backend([])
        backend.config.add_account.return_value = "mr_snuggle"
        with mock.patch.object(winui_service.kick_login, "_session_token", return_value="tok"), \
             mock.patch.object(winui_service, "fetch_kick_username", return_value="Mr_Snuggle"), \
             mock.patch.object(winui_service.CookieManager, "save_cookies"):
            result = backend.finish_login({"login_id": "L"})
        self.assertTrue(result["ok"])
        backend.config.add_account.assert_called_with("Mr_Snuggle", kick_username="Mr_Snuggle")

    def test_typed_name_when_kick_does_not_say(self):
        from core.service import accounts as winui_service  # finish_login lives there
        backend = self.make_backend([])
        backend.config.add_account.return_value = "someone"
        backend._detect_logged_in_kick_name = mock.Mock(return_value=None)
        with mock.patch.object(winui_service.kick_login, "_session_token", return_value="tok"), \
             mock.patch.object(winui_service, "fetch_kick_username", return_value=None), \
             mock.patch.object(winui_service.CookieManager, "save_cookies"):
            result = backend.finish_login({"login_id": "L"})
        self.assertTrue(result["ok"])
        backend.config.add_account.assert_called_with("someone", kick_username=None)

    def test_relogin_keeps_a_chosen_name(self):
        from core.service import accounts as winui_service  # finish_login lives there
        backend = self.make_backend([{"id": "mr_snuggle", "name": "Main account", "kick_username": "Mr_Snuggle"}])
        with mock.patch.object(winui_service.kick_login, "_session_token", return_value="tok"), \
             mock.patch.object(winui_service, "fetch_kick_username", return_value="Mr_Snuggle"), \
             mock.patch.object(winui_service.CookieManager, "save_cookies"):
            result = backend.finish_login({"login_id": "L", "account_id": "mr_snuggle"})
        self.assertEqual(result["account_name"], "Main account")
        backend.config.update_account_name.assert_not_called()

    def test_config_keeps_username_and_chosen_name(self):
        import tempfile
        from core.config import Config
        cfg = Config.__new__(Config)
        cfg.accounts = [{"id": "a", "name": "Old_Name", "kick_username": "Old_Name"}, {"id": "b", "name": "Friendly", "kick_username": "B"}]
        cfg.save = mock.Mock()
        cfg.set_kick_username("a", "New_Name")
        cfg.set_kick_username("b", "B2")
        self.assertEqual(cfg.accounts[0]["name"], "New_Name")  # was never renamed: follows Kick
        self.assertEqual(cfg.accounts[1]["name"], "Friendly")  # renamed by hand: stays


class WorkerApiTests(unittest.TestCase):
    def _worker(self):
        from core.worker import StreamWorker
        worker = StreamWorker.__new__(StreamWorker)
        worker.url = "https://kick.com/streamer"
        worker.driver = mock.Mock()
        worker._last_live_check = 0.0
        worker._live_check_interval = 30
        worker._last_live_value = True
        worker._last_live_source = ""
        return worker

    def test_live_check_uses_the_api_not_the_page(self):
        worker = self._worker()
        with mock.patch.object(api, "kick_live_status_by_api", return_value=False):
            self.assertFalse(worker.is_stream_live())
        worker.driver.execute_async_script.assert_not_called()
        self.assertEqual(worker._last_live_source, "api")

    def test_category_uses_the_api_not_the_page(self):
        worker = self._worker()
        with mock.patch.object(api, "kick_channel_category_id", return_value=13):
            self.assertEqual(worker.get_streamer_category_id(), 13)
        worker.driver.execute_async_script.assert_not_called()

    def test_switches_only_after_kick_says_no_twice(self):
        worker = self._worker()
        worker.campaign_id, worker.account_id = "c1", "a"
        worker._last_counts_check, worker._counts_check_interval, worker._not_counting_checks = 0.0, 300, 0
        with mock.patch.object(api, "stream_counts_for_campaign", return_value=False):
            self.assertFalse(worker._stream_stopped_counting())
            worker._last_counts_check = 0.0
            self.assertTrue(worker._stream_stopped_counting())
        worker._not_counting_checks, worker._last_counts_check = 1, 0.0
        with mock.patch.object(api, "stream_counts_for_campaign", return_value=None):
            self.assertFalse(worker._stream_stopped_counting())


if __name__ == "__main__":
    unittest.main()
