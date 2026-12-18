"""Twitch points miner: messages, watch slots and gift subs, with a fake Twitch."""
import json
import socket
import threading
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
