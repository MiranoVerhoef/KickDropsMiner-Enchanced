"""Twitch points miner: messages, watch slots and gift subs, with a fake Twitch."""
import json
import socket
import threading
import time
import unittest

from core.twitch import miner as m
from core.twitch import ws as websocket


class FakeStore:
    def __init__(self, data=None):
        self.data = dict(data or {"login": "miranov", "user_id": "1", "device_id": "d", "access_token": "t"})

    def load(self):
        return dict(self.data)

    def save(self, data):
        self.data = dict(data)


class FakeClient:
    user_id = "1"
    token = "t"

    def __init__(self):
        self.claims, self.raids, self.moments = [], [], []

    def claim_points(self, cid, claim_id):
        self.claims.append((cid, claim_id))

    def join_raid(self, raid_id):
        self.raids.append(raid_id)

    def claim_moment(self, moment_id):
        self.moments.append(moment_id)

    def gift_subs(self):
        return [{"id": "g1", "channel": "MikaRS", "channel_id": "9", "gifter": "Mantax69", "tier": "Tier 1",
                 "ends_at": "2026-12-25T18:50:00Z"}]


def make_miner(settings=None):
    out = {"logs": [], "points": [], "subs": []}
    miner = m.TwitchMiner(
        FakeStore(), lambda: dict(settings or {}),
        on_log=lambda message, channel: out["logs"].append(message),
        on_points=lambda *args: out["points"].append(args),
        on_subs=lambda subs, first: out["subs"].append((subs, first)) or subs,
    )
    miner.client = FakeClient()
    for cid, login, balance in (("10", "shroud", 2_400_000), ("11", "b0aty", 1_200_000), ("12", "enardo", 500_000)):
        c = m.Channel(cid, login, login)
        c.balance = balance
        miner.channels[cid] = c
    return miner, out


class MinerTests(unittest.TestCase):
    def test_points_earned_is_recorded_with_its_reason(self):
        miner, out = make_miner()
        miner._handle("community-points-user-v1.1", {"type": "points-earned", "data": {
            "balance": {"channel_id": "10", "balance": 2_400_450},
            "point_gain": {"total_points": 450, "reason_code": "WATCH_STREAK"}}})
        self.assertEqual(("miranov", "shroud", 2_400_450, "Watch Streak", ("streak", "+450 - Watch Streak")),
                         out["points"][-1])
        self.assertTrue(miner.channels["10"].streak_done)
        self.assertIn("+450 → shroud (2.40M) - Reason: WATCH_STREAK.", out["logs"][-1])

    def test_bonus_chest_and_moment_are_claimed_unless_turned_off(self):
        miner, _ = make_miner()
        miner._handle("community-points-user-v1.1", {"type": "claim-available",
                                                     "data": {"claim": {"channel_id": "11", "id": "c1"}}})
        miner._handle("community-moments-channel-v1.11", {"type": "active", "data": {"moment_id": "mo1"}})
        self.assertEqual([("11", "c1")], miner.client.claims)
        self.assertEqual(["mo1"], miner.client.moments)
        off, _ = make_miner({"twitch_bonus_chests": False})
        off._handle("community-points-user-v1.1", {"type": "claim-available",
                                                   "data": {"claim": {"channel_id": "11", "id": "c1"}}})
        self.assertEqual([], off.client.claims)

    def test_raid_joined_once(self):
        miner, out = make_miner()
        raid = {"type": "raid_update_v2", "raid": {"id": "r1", "target_login": "enardo", "target_display_name": "Enardo"}}
        miner._handle("raid.10", raid)
        miner._handle("raid.10", raid)
        self.assertEqual(["r1"], miner.client.raids)
        self.assertIn("Joining raid from shroud to Enardo", out["logs"][-1])

    def test_live_and_offline_messages(self):
        miner, _ = make_miner()
        miner._handle("video-playback-by-id.12", {"type": "stream-up", "server_time": 1})
        self.assertTrue(miner.channels["12"].online)
        miner._handle("video-playback-by-id.12", {"type": "stream-down", "server_time": 2})
        self.assertFalse(miner.channels["12"].online)

    def test_two_slots_open_streak_first_then_most_points(self):
        miner, _ = make_miner()
        for c in miner.channels.values():
            c.went_live("b" + c.id)
        miner.channels["10"].streak_done = True
        miner.channels["11"].streak_done = True
        self.assertEqual(["enardo", "shroud"], [c.login for c in miner._pick()])
        miner.channels["12"].watched = m.STREAK_SECONDS
        self.assertEqual(["shroud", "b0aty"], [c.login for c in miner._pick()])
        off, _ = make_miner({"twitch_watch_streaks": False})
        for c in off.channels.values():
            c.went_live("b")
        self.assertEqual(["shroud", "b0aty"], [c.login for c in off._pick()])

    def test_new_stream_reopens_the_streak(self):
        c = m.Channel("1", "x", "x")
        c.went_live("a")
        c.watched, c.streak_done = 500, True
        c.went_live("a")
        self.assertTrue(c.streak_done)
        c.went_live("b")
        self.assertEqual((0, False), (c.watched, c.streak_done))

    def test_gift_subs_match_imported_keys_and_first_sync_is_quiet(self):
        miner, out = make_miner()
        miner._sync_gift_subs()
        subs, first = out["subs"][-1]
        self.assertTrue(first)
        # the importer's key for "ends at 2026-12-25 19:50:00+01:00"
        self.assertEqual("twitch|miranov|mikars|2026-12-25T18:50", subs[0]["key"])
        self.assertEqual("", subs[0]["received_at"])
        miner._sync_gift_subs()
        self.assertFalse(out["subs"][-1][1])

    def test_own_and_prime_subs_are_added_next_to_gifts(self):
        miner, out = make_miner()
        miner.client.all_subs = lambda: [
            {"id": "g1", "channel": "MikaRS", "channel_id": "9", "gifter": "Mantax69", "tier": "Tier 1",
             "ends_at": "2026-12-25T18:50:00Z", "kind": "gift"},
            {"id": "p1", "channel": "shroud", "channel_id": "10", "gifter": "", "tier": "Tier 1",
             "ends_at": "2027-01-02T10:00:00Z", "kind": "prime", "renews": False}]
        miner._sync_gift_subs()
        subs, _first = out["subs"][-1]
        self.assertEqual([("gift", "MikaRS"), ("prime", "shroud")], [(x["kind"], x["channel"]) for x in subs[::-1]])
        prime = [x for x in subs if x["kind"] == "prime"][0]
        self.assertEqual("twitch|miranov|shroud|prime|p1", prime["key"])


BET = {"strategy": "SMART", "percentage": 5, "percentage_gap": 20, "max_points": 50000, "minimum_points": 0,
       "stealth_mode": False, "delay_mode": "FROM_END", "delay": 6}


def event(users, points, top=(100_000, 100_000)):
    return {"id": "e1", "status": "ACTIVE", "title": "Win?", "prediction_window_seconds": 120,
            "created_at": "2026-12-18T12:00:00Z",
            "outcomes": [{"id": f"o{i}", "title": t, "total_users": u, "total_points": p, "top_predictors": [{"points": tp}]}
                         for i, (t, u, p, tp) in enumerate(zip(("Yes", "No"), users, points, top))]}


class PredictionTests(unittest.TestCase):
    def test_smart_follows_the_crowd_unless_it_is_close(self):
        outcome, amount = m.choose_bet(event((80, 20), (10_000, 40_000)), 100_000, BET)
        self.assertEqual(("Yes", 5000), (outcome["title"], amount))  # clear favourite
        outcome, _ = m.choose_bet(event((55, 45), (40_000, 10_000)), 100_000, BET)
        self.assertEqual("No", outcome["title"])  # close: best odds

    def test_other_strategies_max_points_and_stealth(self):
        e = event((10, 90), (90_000, 10_000), top=(70_000, 300))
        self.assertEqual("No", m.choose_bet(e, 10_000_000, {**BET, "strategy": "MOST_VOTED"})[0]["title"])
        self.assertEqual("No", m.choose_bet(e, 10_000_000, {**BET, "strategy": "HIGH_ODDS"})[0]["title"])
        self.assertEqual("Yes", m.choose_bet(e, 10_000_000, {**BET, "strategy": "SMART_MONEY"})[0]["title"])
        self.assertEqual(50_000, m.choose_bet(e, 10_000_000, {**BET, "strategy": "NUMBER_1"})[1])
        self.assertEqual(300, m.choose_bet(e, 10_000_000, {**BET, "strategy": "NUMBER_2", "stealth_mode": True})[1])

    def test_skips_tiny_bets_and_minimum_balance(self):
        self.assertIsNone(m.choose_bet(event((80, 20), (1, 1)), 100, BET))
        self.assertIsNone(m.choose_bet(event((80, 20), (1, 1)), 100_000, {**BET, "minimum_points": 200_000}))

    def test_bet_timing(self):
        e = event((1, 1), (1, 1))
        self.assertEqual(114, m.bet_delay(e, BET))
        self.assertEqual(6, m.bet_delay(e, {**BET, "delay_mode": "FROM_START"}))
        self.assertEqual(60, m.bet_delay(e, {**BET, "delay_mode": "PERCENTAGE", "delay": 0.5}))

    def test_bet_placed_and_result_marked(self):
        miner, out = make_miner({"twitch_predictions": True, "twitch_bet": BET})
        miner.client.made = []
        miner.client.make_prediction = lambda *a: miner.client.made.append(a)
        miner.channels["10"].went_live("b")
        e = event((80, 20), (10_000, 40_000))
        miner._predictions["e1"] = {"event": e, "timer": None, "placed": None, "channel": miner.channels["10"]}
        miner._place_bet("e1")
        self.assertEqual([("e1", "o0", 50_000)], miner.client.made)
        self.assertEqual(("prediction", "Prediction made: 50000 on Yes"), out["points"][-1][4])
        miner._handle("predictions-user-v1.1", {"type": "prediction-result", "data": {"prediction": {
            "channel_id": "10", "event_id": "e1", "points": 50_000, "result": {"type": "WIN", "points_won": 120_000}}}})
        self.assertEqual(("win", "WIN: +70000"), out["points"][-1][4])


def campaign(cid, game, game_id, ends, drops, allowed=None, connected=True):
    return {"id": cid, "name": f"{game} drops", "status": "ACTIVE", "game": game, "game_id": game_id, "game_slug": "",
            "game_image": "", "image": "", "starts_at": "2026-12-01T00:00:00Z", "ends_at": ends, "connected": connected,
            "link_url": "https://example.test/link", "allowed": allowed,
            "drops": [{"id": did, "name": name, "required": req, "subs": 0, "starts_at": "2026-12-01T00:00:00Z",
                       "ends_at": ends, "benefits": [{"id": "b-" + did, "name": name, "image": ""}],
                       "current": 0, "claimed": False, "instance_id": ""} for did, name, req in drops]}


def rust_stream(cid, login, viewers):
    return {"id": cid, "login": login, "name": login, "viewers": viewers, "game": "Rust"}


class DropClient:
    def __init__(self, campaigns, progress=None, games=None, streams=None):
        self.campaigns, self.progress = campaigns, progress or {}
        self.games, self.streams = games or {}, streams or []
        self.claimed = []

    def drop_game_channels(self):
        return {}

    def drop_campaigns(self, channel_ids=(), games=()):
        import copy
        return copy.deepcopy(self.campaigns)

    def drop_inventory(self):
        return self.progress, [{"id": "old1", "name": "Old skin", "image": "", "game": "Rust", "at": "2026-11-01"}]

    def claim_drop(self, instance_id):
        self.claimed.append(instance_id)
        return True

    def stream_games(self, ids, viewers=False):
        return {i: g for i, g in self.games.items() if i in ids}

    def drop_streams(self, game, limit=30):
        return [s for s in self.streams if s.get("game") == game]


class DropTests(unittest.TestCase):
    def miner(self, client, settings=None):
        out = {"logs": [], "claimed": [], "snap": []}
        miner, _ = make_miner(settings or {})
        miner.on_log = lambda message, channel: out["logs"].append(message)
        miner.on_claimed = lambda entries, quiet: out["claimed"].append((entries, quiet))
        miner.on_drops = lambda snap: out["snap"].append(snap)
        miner.client = client
        for c in miner.channels.values():
            c.went_live("b" + c.id)
        return miner, out

    def test_followed_channel_streaming_the_game_is_watched_first(self):
        client = DropClient([campaign("c1", "Rust", "263490", "2099-01-01T00:00:00Z", [("d1", "Hoodie", 60)])],
                            games={"11": ("263490", "Rust"), "10": ("1", "Just Chatting")},
                            streams=[rust_stream("11", "b0aty", 300)])
        miner, out = self.miner(client)
        miner._sync_drops()
        miner._choose_drop_target()
        self.assertEqual("b0aty", miner.drop_target[0].login)
        self.assertEqual(["b0aty", "shroud"], [c.login for c in miner._pick()])
        self.assertTrue(any("Watching b0aty (a channel you follow) for Rust: Hoodie" in line for line in out["logs"]))
        self.assertEqual([([miner._history_entry({"id": "old1", "name": "Old skin", "image": "", "game": "Rust",
                                                   "at": "2026-11-01"})], True)], out["claimed"])

    def test_claimed_rewards_take_names_and_pictures_from_their_campaign(self):
        rust = campaign("c1", "Rust", "263490", "2099-01-01T00:00:00Z", [("d1", "Hoodie", 60)])
        rust["game_image"] = "https://x.test/box-{width}x{height}.jpg"
        rust["drops"][0]["benefits"][0].update(name="Hazmat Hoodie", image="https://x.test/hoodie.png")
        miner, _ = self.miner(DropClient([rust]))
        entry = miner._history_entry({"id": "b-d1", "name": "Hoodie", "image": "", "game": "Rust", "at": "2026-12-01"},
                                     {"b-d1": (rust, rust["drops"][0]["benefits"][0])})
        self.assertEqual(("Hazmat Hoodie", "https://x.test/hoodie.png", "Rust drops", "c1", "https://x.test/box-144x192.jpg"),
                         (entry["reward"], entry["image"], entry["campaign"], entry["campaign_id"], entry["game_image"]))

    def test_followed_only_needs_the_auto_list_for_other_channels(self):
        rust = campaign("c1", "Rust", "263490", "2099-01-01T00:00:00Z", [("d1", "Hoodie", 60)])
        client = DropClient([rust], streams=[{"id": "99", "login": "oilrats", "name": "Oilrats", "viewers": 8000,
                                              "game": "Rust"}])
        miner, _ = self.miner(client, {"twitch_drops_followed_only": True})
        miner._sync_drops()
        miner._choose_drop_target()
        self.assertIsNone(miner.drop_target)
        miner, _ = self.miner(client, {"auto_add_games": ["Rust"], "twitch_drops_followed_only": False})
        miner._sync_drops()
        miner._choose_drop_target()
        self.assertEqual("oilrats", miner.drop_target[0].login)
        self.assertEqual("oilrats", miner._pick()[0].login)

    def test_allow_list_and_order(self):
        soon = campaign("c2", "Marvel Rivals", "5", "2099-01-01T00:00:00Z", [("d2", "Skin", 30)],
                        allowed=[{"id": "12", "login": "enardo", "name": "enardo"}])
        late = campaign("c1", "Rust", "263490", "2099-06-01T00:00:00Z", [("d1", "Hoodie", 60)])
        client = DropClient([late, soon], games={"10": ("5", "Marvel Rivals"), "12": ("5", "Marvel Rivals"),
                                                 "11": ("263490", "Rust")})
        miner, _ = self.miner(client)
        miner._sync_drops()
        miner._choose_drop_target()
        self.assertEqual(("enardo", "c2"), (miner.drop_target[0].login, miner.drop_target[1]))  # ends first, allowed

    def test_unlinked_campaign_is_skipped_and_told_once(self):
        client = DropClient([campaign("c1", "Rust", "263490", "2099-01-01T00:00:00Z", [("d1", "Hoodie", 60)],
                                      connected=False)], games={"11": ("263490", "Rust")})
        miner, out = self.miner(client, {"auto_add_games": ["rust"]})
        miner._sync_drops()
        miner._sync_drops()
        miner._choose_drop_target()
        self.assertIsNone(miner.drop_target)
        self.assertEqual(1, sum("link your account" in line for line in out["logs"]))

    def test_progress_then_claim(self):
        client = DropClient([campaign("c1", "Rust", "263490", "2099-01-01T00:00:00Z", [("d1", "Hoodie", 60)])],
                            progress={"d1": {"current": 59, "claimed": False, "instance_id": "", "campaign_id": "c1"}},
                            games={"11": ("263490", "Rust")})
        miner, out = self.miner(client)
        miner._sync_drops()
        self.assertEqual(59, miner.campaigns["c1"]["drops"][0]["current"])
        miner._handle("user-drop-events.1", {"type": "drop-progress", "data": {
            "drop_id": "d1", "channel_id": "11", "current_progress_min": 60, "required_progress_min": 60}})
        self.assertIn("b0aty: Rust: Hoodie: 60/60 min", out["logs"][-1])
        miner._handle("user-drop-events.1", {"type": "drop-claim", "data": {"drop_id": "d1", "drop_instance_id": "i1"}})
        self.assertEqual(["i1"], client.claimed)
        entries, quiet = out["claimed"][-1]
        self.assertFalse(quiet)
        self.assertEqual(("twitch|miranov|b-d1", "Hoodie", "Rust"), (entries[0]["key"], entries[0]["reward"],
                                                                      entries[0]["game"]))
        self.assertIn("Claimed Hoodie - Rust", out["logs"][-1])
        miner._choose_drop_target()
        self.assertIsNone(miner.drop_target)  # nothing left to earn

    def test_fully_watched_drop_waits_for_its_claim_without_hopping_channels(self):
        done = {"d1": {"current": 60, "claimed": False, "instance_id": "", "campaign_id": "c1"}}
        client = DropClient([campaign("c1", "Rust", "263490", "2099-01-01T00:00:00Z", [("d1", "Hoodie", 60)])],
                            progress=done, games={"11": ("263490", "Rust")})
        miner, out = self.miner(client)
        miner._drops_at = time.monotonic() + m.DROPS_SYNC_SECONDS
        miner._sync_drops()
        miner._choose_drop_target()
        self.assertIsNone(miner.drop_target)  # 60/60: more watching won't help
        self.assertLess(miner._drops_at, time.monotonic() + m.CLAIM_RETRY_SECONDS + 5)  # asks again soon
        self.assertEqual(1, sum("Hoodie is fully watched" in line for line in out["logs"]))
        client.claim_drop = lambda instance_id: setattr(client, "last_claim_status", "DROP_INSTANCE_NOT_ELIGIBLE")
        done["d1"]["instance_id"] = "i1"
        miner._sync_drops()
        miner._sync_drops()
        self.assertEqual(1, sum("DROP_INSTANCE_NOT_ELIGIBLE" in line for line in out["logs"]))  # told once

    def test_no_progress_moves_to_another_channel(self):
        client = DropClient([campaign("c1", "Rust", "263490", "2099-01-01T00:00:00Z", [("d1", "Hoodie", 60)])],
                            games={"11": ("263490", "Rust"), "12": ("263490", "Rust")},
                            streams=[rust_stream("11", "b0aty", 300), rust_stream("12", "enardo", 200)])
        miner, _ = self.miner(client)
        miner._sync_drops()
        miner._choose_drop_target()
        first = miner.drop_target[0].login
        long_ago = time.monotonic() - m.DROP_STUCK_SECONDS - 60  # the clock may start at boot (CI runners)
        miner._drop_watch["since"] = miner._drop_watch["progress_at"] = long_ago
        miner._check_drop_stuck()
        miner._choose_drop_target()
        self.assertNotEqual(first, miner.drop_target[0].login)

    def test_drops_off(self):
        client = DropClient([campaign("c1", "Rust", "263490", "2099-01-01T00:00:00Z", [("d1", "Hoodie", 60)])],
                            games={"11": ("263490", "Rust")})
        miner, _ = self.miner(client, {"twitch_drops": False})
        miner._sync_drops()
        miner._choose_drop_target()
        self.assertIsNone(miner.drop_target)


class ParseCampaignTests(unittest.TestCase):
    def test_twitch_shape(self):
        from core.twitch import client as tw
        raw = {"id": "c1", "name": "Rust drops", "status": "ACTIVE", "startAt": "2026-12-01T00:00:00Z",
               "endAt": "2026-12-31T00:00:00Z", "accountLinkURL": "https://rust.example/link", "imageURL": "img",
               "self": {"isAccountConnected": True},
               "game": {"id": "263490", "displayName": "Rust", "slug": "rust", "boxArtURL": "box"},
               "allow": {"isEnabled": True, "channels": [{"id": "5", "name": "hjune", "displayName": "hJune"}]},
               "timeBasedDrops": [
                   {"id": "d2", "name": "Jacket", "requiredMinutesWatched": 120, "requiredSubs": 0,
                    "startAt": "2026-12-01T00:00:00Z", "endAt": "2026-12-31T00:00:00Z",
                    "benefitEdges": [{"benefit": {"id": "b2", "name": "Jacket", "imageAssetURL": "j.png"}}]},
                   {"id": "d1", "name": "Hoodie", "requiredMinutesWatched": 60, "requiredSubs": 0,
                    "startAt": "2026-12-01T00:00:00Z", "endAt": "2026-12-31T00:00:00Z", "benefitEdges": []}]}
        c = tw.parse_campaign(raw)
        self.assertEqual(("Rust", "263490", True, "box"), (c["game"], c["game_id"], c["connected"], c["game_image"]))
        self.assertEqual([{"id": "5", "login": "hjune", "name": "hJune"}], c["allowed"])
        self.assertEqual(["d1", "d2"], [d["id"] for d in c["drops"]])
        self.assertEqual([{"id": "b2", "name": "Jacket", "image": "j.png"}], c["drops"][1]["benefits"])
        raw["allow"] = {"isEnabled": False, "channels": None}
        self.assertIsNone(tw.parse_campaign(raw)["allowed"])


class WebSocketTests(unittest.TestCase):
    def test_handshake_text_ping_and_close(self):
        server = socket.socket()
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        port = server.getsockname()[1]

        def serve():
            conn, _ = server.accept()
            request = b""
            while b"\r\n\r\n" not in request:
                request += conn.recv(1024)
            conn.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n\r\n")
            text = json.dumps({"type": "welcome"}).encode()
            conn.sendall(bytes([0x89, 0]) + bytes([0x81, len(text)]) + text)  # a ping, then a message
            first = conn.recv(2)  # the pong (masked)
            conn.recv(4)
            header = conn.recv(2)  # the client's message
            length = header[1] & 0x7F
            mask = conn.recv(4)
            body = bytes(b ^ mask[i % 4] for i, b in enumerate(conn.recv(length)))
            conn.sendall(bytes([0x81, len(body)]) + body)
            conn.sendall(bytes([0x88, 0]))
            self.pong = first[0]
            conn.close()

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        client = websocket.WebSocket(f"ws://127.0.0.1:{port}/v1")
        client.connect()
        self.assertEqual({"type": "welcome"}, json.loads(client.recv(5)))
        client.send("hello")
        self.assertEqual("hello", client.recv(5))
        with self.assertRaises(websocket.Closed):
            client.recv(5)
        thread.join(5)
        server.close()
        self.assertEqual(0x8A, self.pong)


if __name__ == "__main__":
    unittest.main()


class DropChannelOrderTests(unittest.TestCase):
    def rust(self):
        return campaign("c1", "Rust", "263490", "2099-01-01T00:00:00Z", [("d1", "Hoodie", 60)])

    def test_followed_with_drops_beats_a_bigger_stream(self):
        client = DropClient([self.rust()], games={"12": ("263490", "Rust", 600)},
                            streams=[rust_stream("99", "oilrats", 9000), rust_stream("12", "enardo", 600)])
        miner, out = DropTests.miner(DropTests(), client, {"twitch_added_drops": ["c1"]})
        miner._sync_drops()
        miner._choose_drop_target()
        self.assertEqual("enardo", miner.drop_target[0].login)
        self.assertTrue(any("Watching enardo (a channel you follow)" in line for line in out["logs"]))

    def test_followed_without_drops_falls_through_to_the_top_stream(self):
        client = DropClient([self.rust()], games={"12": ("263490", "Rust", 600)},
                            streams=[rust_stream("99", "oilrats", 9000)])
        miner, out = DropTests.miner(DropTests(), client, {"twitch_added_drops": ["c1"]})
        miner._sync_drops()
        miner._choose_drop_target()
        self.assertEqual("oilrats", miner.drop_target[0].login)
        self.assertTrue(any("top stream, 9,000 viewers" in line for line in out["logs"]))

    def test_the_drop_channel_going_offline_looks_again_now(self):
        client = DropClient([self.rust()], games={"12": ("263490", "Rust", 600)},
                            streams=[rust_stream("12", "enardo", 600)])
        miner, _ = DropTests.miner(DropTests(), client)
        miner._sync_drops()
        miner._choose_drop_target()
        miner._target_at = time.monotonic() + 100
        miner._playback_message("12", "stream-down")
        self.assertEqual(0, miner._target_at)


class DropTargetTimingTests(unittest.TestCase):
    def test_a_fresh_campaign_list_picks_the_channel_right_away(self):
        client = DropClient([campaign("c1", "Rust", "263490", "2099-01-01T00:00:00Z", [("d1", "Hoodie", 60)])],
                            games={"11": ("263490", "Rust")})
        miner, _ = DropTests.miner(DropTests(), client)
        miner._target_at = time.monotonic() + 300
        miner._sync_drops()
        self.assertEqual(0, miner._target_at)


class WatchNotifyTests(unittest.TestCase):
    def test_a_new_drop_channel_sends_one_started_watching(self):
        rust = campaign("c1", "Rust", "263490", "2099-01-01T00:00:00Z", [("d1", "Hoodie", 60)])
        miner, _ = DropTests.miner(DropTests(), DropClient([rust]), {})
        sent = []
        miner.on_watch = lambda channel, text: sent.append((channel, text))
        a, b = m.Channel("1", "oilrats", "Oilrats"), m.Channel("2", "b0aty", "B0aty")
        miner._set_drop_target(a, rust)
        miner._set_drop_target(a, rust)
        miner._set_drop_target(b, rust)
        self.assertEqual([("Oilrats", "Rust: Hoodie"), ("B0aty", "Rust: Hoodie")], sent)


class FallbackTests(unittest.TestCase):
    def test_with_nothing_else_the_next_campaign_uses_the_top_stream(self):
        apex = campaign("c2", "Apex", "511224", "2098-01-01T00:00:00Z", [("d2", "Charm", 60)])
        client = DropClient([apex], streams=[{"id": "9", "login": "big", "name": "Big", "viewers": 900, "game": "Apex"}])
        client.drop_streams = lambda game, limit=30: client.streams
        miner, _ = DropTests.miner(DropTests(), client, {})
        miner._sync_drops()
        miner._choose_drop_target()
        self.assertEqual("big", miner.drop_target[0].login)

    def test_followed_only_keeps_waiting(self):
        apex = campaign("c2", "Apex", "511224", "2098-01-01T00:00:00Z", [("d2", "Charm", 60)])
        client = DropClient([apex], streams=[{"id": "9", "login": "big", "name": "Big", "viewers": 900, "game": "Apex"}])
        client.drop_streams = lambda game, limit=30: client.streams
        miner, _ = DropTests.miner(DropTests(), client, {"twitch_drops_followed_only": True})
        miner._sync_drops()
        miner._choose_drop_target()
        self.assertIsNone(miner.drop_target)


class ManualLinkTests(unittest.TestCase):
    def test_an_added_channel_takes_a_watch_slot_and_counts_time(self):
        rust = campaign("c1", "Rust", "263490", "2099-01-01T00:00:00Z", [("d1", "Hoodie", 60)])
        client = DropClient([rust])
        client.channels_by_login = lambda logins: {"xqc": {"id": "77", "login": "xqc", "name": "xQc", "live": True}}
        miner, _ = DropTests.miner(DropTests(), client, {})
        login = miner.login
        miner.settings = lambda: {"twitch_manual": [{"channel": "xqc", "account": login, "minutes": 30}]}
        miner._check_manual()
        self.assertEqual(["77"], [c.id for c in miner._pick()][:1])
        counted = []
        miner.on_manual = lambda channel, seconds: counted.append((channel, seconds))
        miner._manual["xqc"].watched = 0
        self.assertIn("xqc", miner._manual)

    def test_unlinked_campaigns_run_only_when_added(self):
        rust = campaign("c1", "Rust", "263490", "2099-01-01T00:00:00Z", [("d1", "Hoodie", 60)])
        rust["connected"] = False
        self.assertEqual([], m.wanted_campaigns({"c1": rust}, {}))
        self.assertEqual([("c1", True)], [(c["id"], a) for c, a in m.wanted_campaigns({"c1": rust}, {"twitch_added_drops": ["c1"]})])


class QueueButtonTests(unittest.TestCase):
    def test_stop_pauses_drops_and_skip_leaves_the_channel(self):
        rust = campaign("c1", "Rust", "263490", "2099-01-01T00:00:00Z", [("d1", "Hoodie", 60)])
        miner, _ = DropTests.miner(DropTests(), DropClient([rust]), {})
        a = m.Channel("1", "oilrats", "Oilrats")
        miner._set_drop_target(a, rust)
        self.assertEqual("Oilrats", miner.skip_drop_channel())
        self.assertIsNone(miner.drop_target)
        self.assertGreater(miner._skip_until["1"], 0)
        miner._set_drop_target(a, rust)
        miner.settings = lambda: {"twitch_drops_paused": True}
        miner._choose_drop_target()
        self.assertIsNone(miner.drop_target)

    def test_stop_leaves_the_channel_at_once_and_start_looks_right_away(self):
        rust = campaign("c1", "Rust", "263490", "2099-01-01T00:00:00Z", [("d1", "Hoodie", 60)])
        miner, _ = DropTests.miner(DropTests(), DropClient([rust]), {})
        miner.campaigns = {"c1": rust}
        seen = []
        miner.on_drops = seen.append
        miner._set_drop_target(m.Channel("1", "oilrats", "Oilrats"), rust)
        settings = {"twitch_drops_paused": True}
        miner.settings = lambda: settings
        miner.drops_paused(True)
        self.assertIsNone(miner.drop_target)
        self.assertEqual("", seen[-1]["target"])
        # a channel found while Stop was pressed isn't taken
        miner._set_drop_target(m.Channel("2", "other", "Other"), rust)
        self.assertIsNone(miner.drop_target)
        settings["twitch_drops_paused"] = False
        miner._target_at = miner._drops_at = 10 ** 9
        miner.drops_paused(False)
        self.assertTrue(seen[-1]["searching"])
        self.assertEqual(0, miner._target_at)


class DropOrderTests(unittest.TestCase):
    def campaigns(self):
        rust = campaign("c1", "Rust", "263490", "2099-01-01T00:00:00Z", [("d1", "Hoodie", 60)])
        apex = campaign("c2", "Apex", "511224", "2098-01-01T00:00:00Z", [("d2", "Charm", 60)])
        return {"c1": rust, "c2": apex}

    def test_your_order_comes_first(self):
        found = m.wanted_campaigns(self.campaigns(), {"auto_add_games": ["Apex"], "twitch_drop_order": ["c1", "c2"]})
        self.assertEqual(["c1", "c2"], [c["id"] for c, _ in found])

    def test_followed_only_keeps_auto_games_on_followed_channels(self):
        settings = {"auto_add_games": ["Apex"], "twitch_added_drops": ["c1"], "twitch_drops_followed_only": True}
        found = dict((c["id"], anywhere) for c, anywhere in m.wanted_campaigns(self.campaigns(), settings))
        self.assertEqual({"c1": True, "c2": False}, found)
        self.assertEqual("followed", m.drops_mode(settings))
        self.assertEqual("all", m.drops_mode({"twitch_drops_all": True}))
        self.assertEqual("off", m.drops_mode({"twitch_drops": False, "twitch_drops_all": True}))


class AddedDropTests(unittest.TestCase):
    def test_added_campaigns_go_first_and_may_use_any_channel(self):
        rust = campaign("c1", "Rust", "263490", "2099-01-01T00:00:00Z", [("d1", "Hoodie", 60)])
        apex = campaign("c2", "Apex", "511224", "2098-01-01T00:00:00Z", [("d2", "Charm", 60)])
        found = m.wanted_campaigns({"c1": rust, "c2": apex}, {"auto_add_games": ["Apex"], "twitch_added_drops": ["c1"]})
        self.assertEqual([("c1", True), ("c2", True)], [(c["id"], anywhere) for c, anywhere in found])

    def test_limited_channels_pick_the_biggest_stream(self):
        rust = campaign("c1", "Rust", "263490", "2099-01-01T00:00:00Z", [("d1", "Hoodie", 60)],
                        allowed=[{"id": "7", "login": "small", "name": "Small"}, {"id": "8", "login": "big", "name": "Big"}])
        client = DropClient([rust], games={"7": ("263490", "Rust", 40), "8": ("263490", "Rust", 9000)})
        miner, _ = DropTests.miner(DropTests(), client, {"twitch_added_drops": ["c1"]})
        miner._sync_drops()
        miner._choose_drop_target()
        self.assertEqual("big", miner.drop_target[0].login)


class CampaignListTests(unittest.TestCase):
    def test_campaigns_come_from_live_channels_when_the_full_list_is_empty(self):
        from core.twitch import client as tw
        client = tw.TwitchClient.__new__(tw.TwitchClient)
        client.user_id = "1"
        client.query = lambda text, variables=None: {"currentUser": {"id": "1"}}
        client.query_many = lambda text, sets: [{"channelDropCampaignsProgress": [
            {"id": "c7", "name": "Rust drops", "game": {"id": "263490", "name": "Rust"}}]} for _ in sets]
        found = client.drop_campaigns(["5"], [])
        self.assertEqual([("c7", "Rust", True)], [(c["id"], c["game"], c["connected"]) for c in found])

    def test_campaigns_of_every_game_come_with_their_drops(self):
        from core.twitch import client as tw
        client = tw.TwitchClient.__new__(tw.TwitchClient)
        client.user_id = "1"
        drop = {"id": "d1", "name": "Charm", "requiredMinutesWatched": 60, "benefitEdges": []}
        client.query = lambda text, variables=None: (
            {"streams": {"edges": [{"cursor": "a", "node": {"broadcaster": {"id": "9"}, "game": {"name": "Apex"}}},
                                   {"cursor": "b", "node": {"broadcaster": {"id": "8"}, "game": {"name": "Apex"}}}],
                         "pageInfo": {"hasNextPage": False}}} if "streams" in text else {"currentUser": {"id": "1"}})
        self.assertEqual({"Apex": "9"}, client.drop_game_channels())

        def many(text, sets):
            if "viewerDropCampaigns" in text:  # one channel shares its drops, the other answers nothing
                return [{"channel": {"viewerDropCampaigns": [{"id": "c1", "name": "Apex S5", "game": {"name": "Apex"},
                                                               "timeBasedDrops": [drop]}]}}, None]
            if "channelDropCampaignsProgress" in text:
                return [{"channelDropCampaignsProgress": [{"id": "c2", "name": "OSRS", "game": {"name": "OSRS"}}]}]
            if "user(id" in text:
                return [None]
            return [{"dropCampaign": {"id": "c2", "name": "OSRS", "game": {"name": "OSRS"}, "timeBasedDrops": [drop]}}]
        client.query_many = many
        found = {c["id"]: [d["name"] for d in c["drops"]] for c in client.drop_campaigns(["9", "7"], [])}
        self.assertEqual({"c1": ["Charm"], "c2": ["Charm"]}, found)
        self.assertEqual(0, client.last_dashboard["without details"])

    def test_upcoming_campaigns_show_and_failed_details_fall_back_to_the_list(self):
        from core.twitch import client as tw
        dash = [{"id": "a", "name": "Running", "status": "ACTIVE", "game": {"displayName": "Rust"}},
                {"id": "u", "name": "Soon", "status": "UPCOMING", "game": {"displayName": "Deadlock"},
                 "startAt": "2099-01-01T00:00:00Z"},
                {"id": "x", "name": "Gone", "status": "EXPIRED"}]
        client = tw.TwitchClient.__new__(tw.TwitchClient)
        client.user_id = "1"
        client.query = lambda text, variables=None: {"currentUser": {"dropCampaigns": dash}}
        client.query_many = lambda text, sets: [{"user": {"dropCampaign": dict(dash[0], timeBasedDrops=[])}}, None]
        found = client.drop_campaigns()
        self.assertEqual([("a", "Running"), ("u", "Soon")], [(c["id"], c["name"]) for c in found])
        self.assertEqual("Deadlock", found[1]["game"])
        self.assertEqual([], m.open_drops(dict(found[1], drops=[{"claimed": False, "subs": 0, "required": 60,
                                                                  "starts_at": "2099-01-01", "ends_at": ""}])))


class TwitchDropsCacheTests(unittest.TestCase):
    def test_list_is_saved_and_shown_after_a_restart(self):
        import tempfile
        from core.service import twitch as service
        folder = tempfile.mkdtemp()
        old = service.DATA_DIR
        service.DATA_DIR = folder
        try:
            def make():
                backend = service.TwitchMixin.__new__(service.TwitchMixin)
                backend.emit = lambda event: None
                backend._twitch_accounts = lambda: [{"login": "me"}]
                backend._twitch_miners = {}
                return backend
            first = make()
            first._twitch_drops_changed({"login": "me", "campaigns": [{"id": "c1"}], "synced": "2026-12-18T10:00:00"})
            again = make()
            # a fresh start reports an empty list before it has checked Twitch: the saved one stays
            again._twitch_drops_changed({"login": "me", "campaigns": [], "synced": ""})
            answer = again.twitch_drops({})
            self.assertEqual([[{"id": "c1", "watching": ""}]], [a["campaigns"] for a in answer["accounts"]])
            self.assertTrue(answer["accounts"][0]["cached"])
            # while it looks for the drop channel after a start, the page hears so
            again._twitch_drops_changed({"login": "me", "campaigns": [], "synced": "", "searching": True})
            self.assertTrue(again.twitch_drops({})["accounts"][0]["searching"])
        finally:
            service.DATA_DIR = old
            import shutil
            shutil.rmtree(folder, ignore_errors=True)
