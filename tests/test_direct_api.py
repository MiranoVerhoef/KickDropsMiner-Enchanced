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


if __name__ == "__main__":
    unittest.main()
