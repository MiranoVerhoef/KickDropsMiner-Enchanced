"""Twitch channel points for one account, on every followed channel.

- Twitch's Hermes websocket says when channels go live, when points come in, when a bonus chest can be
  claimed, and about raids and moments, for every followed channel at once.
- Watch time only counts on two channels at a time per account. Those two get a "minute watched" every
  20 seconds after a real playlist and segment request (Twitch ignores watch time without them since 2025).
  Channels whose watch streak is still open this stream come first, then the ones with the most points.
- With chat on, the account sits in the chat of every live followed channel without typing.
"""
from __future__ import annotations

import json
import secrets
import socket
import ssl
import threading
import time
from datetime import datetime, timezone

from core.twitch import client as tw
from core.twitch.importer import _iso_utc
from core.twitch.ws import Closed, WebSocket

WATCH_SECONDS = 20  # one round: each watched channel gets a minute-watched once per round
SLOTS = 2  # Twitch counts watch time on two channels per account at a time
STREAK_SECONDS = 7 * 60  # a watch streak is in after a few minutes of a stream
TOPICS_PER_SOCKET = 50
HERMES_URL = f"wss://hermes.twitch.tv/v1?clientId={tw.CLIENT_ID_WEB}"


def short(points):
    points = int(points or 0)
    if points >= 1_000_000:
        return f"{points / 1_000_000:.2f}M"
    if points >= 10_000:
        return f"{points / 1000:.1f}k"
    return f"{points:,}"


def _now_iso():
    return datetime.now(timezone.utc).isoformat()


def _rid():
    return secrets.token_urlsafe(16)[:21]


class Channel:
    def __init__(self, cid, login, name):
        self.id, self.login, self.name = cid, login, name
        self.balance = None
        self.points_enabled = True
        self.online = False
        self.broadcast_id = ""
        self.game = self.game_id = ""
        self.info_at = 0.0
        self.watched = 0  # seconds watched this stream
        self.streak_done = False
        self.playlist = ""
        self.playlist_at = 0.0
        self.seen = []

    def went_live(self, broadcast_id=""):
        if broadcast_id and broadcast_id != self.broadcast_id:
            self.watched, self.streak_done = 0, False
        self.online = True
        self.broadcast_id = broadcast_id or self.broadcast_id

    def went_offline(self):
        self.online = False
        self.playlist, self.info_at = "", 0.0


class TwitchMiner:
    """Runs in its own threads until stop(). Everything it finds goes out through the callbacks."""

    def __init__(self, store, settings, on_log, on_points, on_subs, on_status=None):
        """store: load() -> {access_token, refresh_token, device_id, user_id, login}, save(dict).
        settings: () -> dict of the twitch_* switches. on_log(message, channel). on_points(login, channel,
        balance, reason, event). on_subs(subs, first_sync). on_status()."""
        self.store, self.settings = store, settings
        self.on_log, self.on_points, self.on_subs = on_log, on_points, on_subs
        self.on_status = on_status or (lambda: None)
        self._stop = threading.Event()
        self._lock = threading.RLock()
        self.channels = {}  # id -> Channel
        self.state, self.error = "starting", ""
        self.watching = []
        self.client = None
        self._topics_version = 0
        self._sockets = []
        self._raids = set()
        self._gift_sync_at = 0.0
        self._thread = None
        self._gen = 0  # each (re)start; threads of an older one end

    # ---- life ----------------------------------------------------------------------------

    @property
    def login(self):
        return (self.store.load() or {}).get("login", "")

    def start(self):
        self._thread = threading.Thread(target=self._run, name=f"twitch-{self.login}", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        for ws in list(self._sockets):
            ws.close()
        self._set_state("stopped")

    @property
    def stopped(self):
        return self._stop.is_set()

    def status(self):
        with self._lock:
            online = [c for c in self.channels.values() if c.online]
            return {"login": self.login, "state": self.state, "error": self.error, "channels": len(self.channels),
                    "online": len(online), "watching": [c.name for c in self.watching]}

    def _set_state(self, state, error=""):
        if (state, error) != (self.state, self.error):
            self.state, self.error = state, error
            try:
                self.on_status()
            except Exception:
                pass

    def _log(self, message, channel=None):
        try:
            self.on_log(message, channel.name if isinstance(channel, Channel) else (channel or ""))
        except Exception:
            pass

    def _alive(self, gen):
        return not self._stop.is_set() and self._gen == gen and self.state == "running"

    def _sleep(self, seconds):
        return self._stop.wait(max(0.0, seconds))

    def _run(self):
        delay = 30
        while not self._stop.is_set():
            try:
                self._setup()
                delay = 30
                self._housekeeping()
                if self.state == "sign_in":
                    return
            except tw.SignInNeeded as exc:
                self._set_state("sign_in", str(exc))
                self._log(f"[{self.login}] {exc}")
                return
            except Exception as exc:  # Twitch down, no internet: try again later
                self._set_state("error", str(exc))
                self._log(f"[{self.login}] Twitch points paused: {exc}. Trying again in {delay // 60 or 1} min.")
                if self._sleep(delay):
                    return
                delay = min(delay * 2, 15 * 60)

    # ---- tokens --------------------------------------------------------------------------

    def _refresh(self):
        """A new access token from the refresh token; raises SignInNeeded when that fails too."""
        saved = dict(self.store.load() or {})
        if not saved.get("refresh_token"):
            raise tw.SignInNeeded("Twitch sign-in expired. Sign in again.")
        fresh = tw.refresh_token(saved["device_id"], saved["refresh_token"])
        saved["access_token"] = fresh["access_token"]
        saved["refresh_token"] = fresh.get("refresh_token") or saved["refresh_token"]
        self.store.save(saved)
        if self.client:
            self.client.token = saved["access_token"]
        return saved

    def _call(self, fn, *args):
        try:
            return fn(*args)
        except tw.SignInNeeded:
            self._refresh()
            return fn(*args)

    # ---- setup and the slow loop -----------------------------------------------------------

    def _setup(self):
        saved = self.store.load() or {}
        token = saved.get("access_token")
        if not token:
            raise tw.SignInNeeded("Not signed in to Twitch.")
        try:
            who = tw.validate(token)
        except tw.SignInNeeded:
            saved = self._refresh()
            who = tw.validate(saved["access_token"])
        if who["login"] and (who["login"] != saved.get("login") or who["user_id"] != saved.get("user_id")):
            saved.update(who)
            self.store.save(saved)
        self.client = tw.TwitchClient(saved["access_token"], saved["device_id"], saved["user_id"], saved["login"])
        self._load_channels(first=True)
        self._gen += 1
        gen = self._gen
        self._set_state("running")
        threading.Thread(target=self._watch_loop, args=(gen,), name=f"twitch-watch-{self.login}", daemon=True).start()
        threading.Thread(target=self._chat_loop, args=(gen,), name=f"twitch-chat-{self.login}", daemon=True).start()
        threading.Thread(target=self._socket_manager, args=(gen,), name=f"twitch-ws-{self.login}", daemon=True).start()

    def _load_channels(self, first=False):
        follows = self._call(self.client.follows)
        with self._lock:
            known = self.channels
            fresh = {}
            for f in follows:
                fresh[f["id"]] = known.get(f["id"]) or Channel(f["id"], f["login"], f["name"])
            added = [c for cid, c in fresh.items() if cid not in known]
            changed = set(fresh) != set(known)
            self.channels = fresh
        if added:
            contexts = self._call(self.client.points_contexts, [c.login for c in added])
            for c in added:
                ctx = contexts.get(c.login) or {}
                c.balance = ctx.get("balance")
                c.points_enabled = ctx.get("points_enabled", True)
                if c.balance is not None:
                    self.on_points(self.login, c.login, c.balance, "Watch", None)
                if ctx.get("claim_id"):
                    self._claim_bonus(c, ctx["claim_id"])
        live = self._call(self.client.live_streams, list(self.channels))
        with self._lock:
            for cid, c in self.channels.items():
                if cid in live:
                    c.went_live(live[cid])
                elif c.online:
                    c.went_offline()
        if first:
            online = sum(1 for c in self.channels.values() if c.online)
            self._log(f"[{self.login}] Loaded {len(self.channels)} followed channels, {online} live now.")
        elif added:
            self._log(f"[{self.login}] Now following {', '.join(c.name for c in added)}.")
        if changed and not first:
            self._topics_version += 1  # the sockets subscribe again with the new list

    def _housekeeping(self):
        next_follows = time.monotonic() + 60 * 60
        next_live = time.monotonic() + 10 * 60
        self._gift_sync_at = time.monotonic() + 5
        while not self._stop.is_set():
            now = time.monotonic()
            if now >= self._gift_sync_at:
                self._gift_sync_at = now + 30 * 60
                self._sync_gift_subs()
            if now >= next_live:
                next_live = now + 10 * 60
                self._call(self._refresh_live)
            if now >= next_follows:
                next_follows = now + 60 * 60
                self._load_channels()
            if self.state != "running":
                return
            self._sleep(15)

    def _refresh_live(self):
        """Backup for missed stream-up/stream-down messages."""
        live = self.client.live_streams(list(self.channels))
        with self._lock:
            for cid, c in self.channels.items():
                if cid in live and not c.online:
                    c.went_live(live[cid])
                elif cid not in live and c.online:
                    c.went_offline()

    # ---- gift subs -----------------------------------------------------------------------

    def _sync_gift_subs(self):
        try:
            found = self._call(self.client.gift_subs)
        except tw.SignInNeeded:
            raise
        except Exception as exc:
            self._log(f"[{self.login}] Couldn't check gift subs: {exc}")
            return
        saved = self.store.load() or {}
        first = not saved.get("subs_synced")
        subs = []
        for g in found:
            ends = _iso_utc(str(g["ends_at"]).replace("Z", "+00:00"))
            if not ends:
                continue
            subs.append({
                "key": f"twitch|{self.login}|{g['channel'].lower()}|{ends[:16]}", "platform": "twitch", "kind": "gift",
                "account": self.login, "channel": g["channel"], "tier": g["tier"], "gifter": g["gifter"],
                "received_at": "" if first else _now_iso(), "ends_at": ends, "source": "twitch",
            })
        new = self.on_subs(subs, first) or []
        for sub in new:
            self._log(f"🎁 [{self.login}] {sub['tier'] or 'Sub'} Gift Sub from {sub['gifter'] or 'Anonymous'} "
                      f"for {sub['channel']}, ends at {sub['ends_at'][:16].replace('T', ' ')} UTC", sub["channel"])
        if first:
            saved["subs_synced"] = True
            self.store.save(saved)

    # ---- websockets ----------------------------------------------------------------------

    def _topics(self):
        uid = self.client.user_id
        topics = [f"community-points-user-v1.{uid}", f"user-subscribe-events-v1.{uid}", f"onsite-notifications.{uid}"]
        with self._lock:
            for cid in self.channels:
                topics += [f"video-playback-by-id.{cid}", f"raid.{cid}", f"community-moments-channel-v1.{cid}"]
        return topics

    def _socket_manager(self, gen):
        """One thread per 50 topics; all of them start again when the followed channels change."""
        while self._alive(gen):
            version = self._topics_version
            topics = self._topics()
            chunks = [topics[i:i + TOPICS_PER_SOCKET] for i in range(0, len(topics), TOPICS_PER_SOCKET)]
            threads = [threading.Thread(target=self._socket_loop, args=(chunk, version, gen), daemon=True)
                       for i, chunk in enumerate(chunks)]
            for thread in threads:
                thread.start()
                if self._sleep(0.5):
                    return
            while self._alive(gen) and self._topics_version == version:
                self._sleep(5)

    def _socket_loop(self, topics, version, gen):
        delay = 5
        url = HERMES_URL
        while self._alive(gen) and self._topics_version == version:
            ws = WebSocket(url, origin="https://www.twitch.tv", user_agent=tw.UA_WEB)
            subscriptions = {}
            try:
                ws.connect()
                self._sockets.append(ws)
                welcome = json.loads(ws.recv(15) or "{}")
                keepalive = int((welcome.get("welcome") or {}).get("keepaliveSec") or 10)
                stamp = lambda: datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
                ws.send(json.dumps({"id": _rid(), "type": "authenticate",
                                    "authenticate": {"token": self.client.token}, "timestamp": stamp()}))
                for topic in topics:
                    sid = _rid()
                    subscriptions[sid] = topic
                    ws.send(json.dumps({"id": _rid(), "type": "subscribe", "timestamp": stamp(),
                                        "subscribe": {"id": sid, "type": "pubsub", "pubsub": {"topic": topic}}}))
                delay, url = 5, HERMES_URL
                while self._alive(gen) and self._topics_version == version:
                    raw = ws.recv(keepalive + 20)
                    if raw is None:
                        raise Closed("no keepalive")
                    message = json.loads(raw)
                    kind = message.get("type")
                    if kind == "notification":
                        note = message.get("notification") or {}
                        topic = subscriptions.get((note.get("subscription") or {}).get("id"))
                        body = note.get("pubsub")
                        if topic and body:
                            self._handle(topic, json.loads(body) if isinstance(body, str) else body)
                    elif kind == "reconnect":
                        url = (message.get("reconnect") or {}).get("url") or HERMES_URL
                        raise Closed("reconnect")
                    elif kind == "authenticateResponse":
                        result = message.get("authenticateResponse") or {}
                        if result.get("result") != "ok":
                            self._refresh()
                            raise Closed("authenticate failed")
            except tw.SignInNeeded as exc:
                self._set_state("sign_in", str(exc))
                self._log(f"[{self.login}] {exc}")
                return
            except Exception:
                pass
            finally:
                ws.close()
                if ws in self._sockets:
                    self._sockets.remove(ws)
            if url == HERMES_URL and self._sleep(delay):
                return
            delay = min(delay * 2, 120)

    def _handle(self, topic, message):
        name, _, ids = topic.partition(".")
        data = message.get("data") if isinstance(message.get("data"), dict) else {}
        kind = message.get("type", "")
        try:
            if name == "community-points-user-v1":
                self._points_message(kind, data)
            elif name == "video-playback-by-id":
                self._playback_message(ids, kind)
            elif name == "raid":
                self._raid_message(ids, kind, message.get("raid") or {})
            elif name == "community-moments-channel-v1" and kind == "active":
                self._moment(ids, data.get("moment_id"))
            elif name in ("user-subscribe-events-v1", "onsite-notifications"):
                if name == "user-subscribe-events-v1" or "sub" in json.dumps(message)[:4000].lower():
                    self._gift_sync_at = min(self._gift_sync_at, time.monotonic() + 10)
        except tw.SignInNeeded:
            raise
        except Exception as exc:
            self._log(f"[{self.login}] Twitch event {kind} failed: {exc}")

    def _channel(self, cid):
        with self._lock:
            return self.channels.get(str(cid))

    def _points_message(self, kind, data):
        if kind == "points-earned":
            balance = tw.dig(data, "balance", "balance")
            c = self._channel(tw.dig(data, "balance", "channel_id") or data.get("channel_id"))
            gain = tw.dig(data, "point_gain", "total_points") or 0
            reason = tw.dig(data, "point_gain", "reason_code") or "WATCH"
            if not c or balance is None:
                return
            c.balance = balance
            event = None
            if reason == "WATCH_STREAK":
                c.streak_done = True
                event = ("streak", f"+{gain} - Watch Streak")
            self._log(f"🚀 +{gain} → {c.name} ({short(balance)}) - Reason: {reason}.", c)
            self.on_points(self.login, c.login, balance, reason.replace("_", " ").title(), event)
        elif kind == "claim-available":
            c = self._channel(tw.dig(data, "claim", "channel_id"))
            claim_id = tw.dig(data, "claim", "id")
            if c and claim_id:
                self._claim_bonus(c, claim_id)
        elif kind == "points-spent":
            c = self._channel(tw.dig(data, "balance", "channel_id"))
            balance = tw.dig(data, "balance", "balance")
            if c and balance is not None:
                c.balance = balance
                self.on_points(self.login, c.login, balance, "Spent", None)

    def _claim_bonus(self, c, claim_id):
        if not self.settings().get("twitch_bonus_chests", True):
            return
        self._log(f"🎁 Claiming the bonus for {c.name}!", c)
        self._call(self.client.claim_points, c.id, claim_id)

    def _moment(self, cid, moment_id):
        c = self._channel(cid)
        if c and moment_id and self.settings().get("twitch_bonus_chests", True):
            self._log(f"🎉 Claiming the moment for {c.name}!", c)
            self._call(self.client.claim_moment, moment_id)

    def _playback_message(self, cid, kind):
        c = self._channel(cid)
        if not c:
            return
        if kind == "stream-up" and not c.online:
            c.went_live("")
            c.info_at = 0.0
            self._log(f"🥳 {c.name} is live!", c)
        elif kind == "viewcount" and not c.online:
            c.went_live("")
        elif kind == "stream-down" and c.online:
            c.went_offline()
            self._log(f"😴 {c.name} went offline.", c)

    def _raid_message(self, cid, kind, raid):
        if kind != "raid_update_v2" or not raid.get("id") or raid["id"] in self._raids:
            return
        if not self.settings().get("twitch_follow_raids", True):
            return
        self._raids.add(raid["id"])
        source = self._channel(cid)
        self._log(f"🎭 Joining raid from {source.name if source else cid} to {raid.get('target_display_name') or raid.get('target_login')}!",
                  source)
        self._call(self.client.join_raid, raid["id"])

    # ---- watching ------------------------------------------------------------------------

    def _pick(self):
        """The two channels to watch: an open watch streak first, then the most points."""
        streaks = self.settings().get("twitch_watch_streaks", True)
        with self._lock:
            live = [c for c in self.channels.values() if c.online and c.points_enabled]

        def key(c):
            open_streak = streaks and not c.streak_done and c.watched < STREAK_SECONDS
            return (0 if open_streak else 1, -(c.balance or 0), c.login)

        return sorted(live, key=key)[:SLOTS]

    def _watch_loop(self, gen):
        while self._alive(gen):
            started = time.monotonic()
            picked = self._pick()
            if [c.id for c in picked] != [c.id for c in self.watching]:
                self.watching = picked
                if picked:
                    self._log(f"👀 [{self.login}] Watching {' and '.join(c.name for c in picked)}.")
                try:
                    self.on_status()
                except Exception:
                    pass
            for c in picked:
                try:
                    if self._watch_once(c):
                        c.watched += WATCH_SECONDS
                except tw.SignInNeeded as exc:
                    try:
                        self._refresh()
                    except tw.SignInNeeded:
                        self._set_state("sign_in", str(exc))
                        self._log(f"[{self.login}] {exc}")
                        return
                except Exception:
                    c.playlist = ""  # a new token and playlist next round
            self._sleep(WATCH_SECONDS - (time.monotonic() - started))

    def _watch_once(self, c):
        now = time.monotonic()
        if now - c.info_at > 10 * 60 or not c.broadcast_id:
            info = self.client.stream_info(c.login)
            c.info_at = now
            if not info:
                c.went_offline()
                return False
            c.went_live(info["broadcast_id"])
            c.game, c.game_id = info["game"], info["game_id"]
        if not c.playlist or now - c.playlist_at > 15 * 60:
            value, signature = self.client.playback_token(c.login)
            c.playlist = self.client.lowest_quality_playlist(c.login, value, signature)
            c.playlist_at = now
        self.client.watch_segments(c.playlist, c.seen)
        return self.client.minute_watched(c.id, c.login, c.broadcast_id, c.game, c.game_id)

    # ---- chat ----------------------------------------------------------------------------

    def _chat_loop(self, gen):
        """Sit in the chat of every live followed channel, without typing."""
        sock, joined, buffer = None, set(), b""
        next_sync = 0.0
        while self._alive(gen):
            if not self.settings().get("twitch_chat", True):
                if sock:
                    sock.close()
                    sock, joined = None, set()
                self._sleep(30)
                continue
            try:
                if sock is None:
                    raw = socket.create_connection(("irc.chat.twitch.tv", 6697), timeout=20)
                    sock = ssl.create_default_context().wrap_socket(raw, server_hostname="irc.chat.twitch.tv")
                    sock.sendall(f"PASS oauth:{self.client.token}\r\nNICK {self.login}\r\n".encode())
                    joined, buffer, next_sync = set(), b"", 0.0
                if time.monotonic() >= next_sync:
                    next_sync = time.monotonic() + 30
                    with self._lock:
                        wanted = {c.login for c in self.channels.values() if c.online}
                    leave = sorted(joined - wanted)
                    if leave:
                        sock.sendall(f"PART {','.join('#' + l for l in leave)}\r\n".encode())
                        joined -= set(leave)
                    # Twitch allows 20 joins per 10 seconds
                    join = sorted(wanted - joined)[:15]
                    if join:
                        sock.sendall(f"JOIN {','.join('#' + l for l in join)}\r\n".encode())
                        joined |= set(join)
                        next_sync = time.monotonic() + 11
                sock.settimeout(5)
                try:
                    chunk = sock.recv(65536)
                except socket.timeout:
                    continue
                if not chunk:
                    raise OSError("chat closed")
                buffer += chunk
                *lines, buffer = buffer.split(b"\r\n")
                for line in lines:
                    if line.startswith(b"PING"):
                        sock.sendall(b"PONG" + line[4:] + b"\r\n")
                    elif b"Login authentication failed" in line:
                        raise OSError("chat sign-in failed")
            except OSError:
                if sock:
                    sock.close()
                sock = None
                if self._sleep(60):
                    break
        if sock:
            sock.close()
