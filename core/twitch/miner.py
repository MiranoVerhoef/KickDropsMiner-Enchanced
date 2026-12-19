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
MIN_BET = 10  # Twitch's smallest prediction
DROPS_SYNC_SECONDS = 15 * 60
DROP_GAMES_SECONDS = 30 * 60  # how long the list of games with drops streams live is kept
CLAIM_RETRY_SECONDS = 2 * 60  # a fully watched drop that isn't claimed yet: check the inventory this often
DROP_TARGET_SECONDS = 2 * 60  # look again for the best drop channel this often
DROP_STUCK_SECONDS = 15 * 60  # watching for a drop this long without progress: try another channel


def _now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


def box_art(url):
    """Twitch box art comes with {width}x{height} placeholders; history wants a real picture."""
    return (url or "").replace("{width}", "144").replace("{height}", "192")


def open_drops(campaign, now=None):
    """Drops of a campaign that can still be earned by watching (a fully watched one only waits for its claim)."""
    now = now or _now_iso()
    return [d for d in campaign.get("drops") or [] if not d["claimed"] and not d["subs"] and d["required"] > 0
            and int(d.get("current") or 0) < d["required"]
            and (d["starts_at"] or "")[:19] <= now and (not d["ends_at"] or d["ends_at"][:19] > now)]


def drops_mode(settings):
    """off, followed (only channels you follow), auto (also the top stream for added campaigns and games on
    your auto-add list) or all (also the top stream for every campaign)."""
    if not settings.get("twitch_drops", True):
        return "off"
    if settings.get("twitch_drops_all", False):
        return "all"
    return "followed" if settings.get("twitch_drops_followed_only", False) else "auto"


def cares_about(campaign, settings):
    """A campaign you asked for: added, in your priority order, or a game on your auto-add list."""
    games = [str(g).lower() for g in settings.get("auto_add_games") or []]
    picked = {str(i) for i in (settings.get("twitch_added_drops") or []) + (settings.get("twitch_drop_order") or [])}
    return campaign["id"] in picked or (campaign.get("game") or "").lower() in games or drops_mode(settings) == "all"


def wanted_campaigns(campaigns, settings, now=None):
    """Campaigns to farm, most wanted first: your own order (the arrows on the Main menu), then campaigns you
    added, then games on the auto-add list in that order, then ending soonest.
    Each comes with whether it may be watched on channels you don't follow."""
    games = [str(g).lower() for g in settings.get("auto_add_games") or []]
    added = [str(i) for i in settings.get("twitch_added_drops") or []]
    order = [str(i) for i in settings.get("twitch_drop_order") or []]
    mode = drops_mode(settings)
    big = 10 ** 6
    out = []
    for c in campaigns.values():
        # an unlinked campaign only when you added it: it watches now and is claimed once you link
        if not open_drops(c, now) or (not c.get("connected") and c["id"] not in added):
            continue
        game = (c.get("game") or "").lower()
        key = (order.index(c["id"]) if c["id"] in order else big,
               added.index(c["id"]) if c["id"] in added else big,
               games.index(game) if game in games else big)
        # an added campaign may always use any channel; games on the auto list too unless you chose followed only
        anywhere = c["id"] in added or mode == "all" or (mode == "auto" and game in games)
        out.append((key, c.get("ends_at") or "9999", c["id"], c, anywhere))
    out.sort(key=lambda item: item[:3])
    return [(c, anywhere) for *_, c, anywhere in out]


def choose_bet(event, balance, bet):
    """(outcome, points) for a prediction, with the old miner's strategies, or None to skip.

    event: Twitch's prediction event (outcomes with total_users, total_points, top_predictors).
    bet: the twitch_bet settings.
    """
    outcomes = [o for o in event.get("outcomes") or [] if o.get("id")]
    if len(outcomes) < 2 or not balance or balance < int(bet.get("minimum_points") or 0):
        return None
    users = sum(int(o.get("total_users") or 0) for o in outcomes)
    points = sum(int(o.get("total_points") or 0) for o in outcomes)

    def share_users(o):
        return 100 * int(o.get("total_users") or 0) / users if users else 0

    def odds(o):
        own = int(o.get("total_points") or 0)
        return points / own if own else 0

    def top_points(o):
        return max([int(p.get("points") or 0) for p in o.get("top_predictors") or []] or [0])

    strategy = str(bet.get("strategy") or "SMART").upper()
    if strategy == "MOST_VOTED":
        outcome = max(outcomes, key=share_users)
    elif strategy == "HIGH_ODDS":
        outcome = max(outcomes, key=odds)
    elif strategy == "PERCENTAGE":
        outcome = max(outcomes, key=lambda o: int(o.get("total_points") or 0))
    elif strategy == "SMART_MONEY":
        outcome = max(outcomes, key=top_points)
    elif strategy.startswith("NUMBER_"):
        index = int(strategy.split("_", 1)[1] or 1) - 1
        if index >= len(outcomes):
            return None
        outcome = outcomes[index]
    else:  # SMART: close call -> best odds, clear favourite -> most voted
        gap = abs(share_users(outcomes[0]) - share_users(outcomes[1]))
        outcome = max(outcomes, key=odds) if gap < int(bet.get("percentage_gap") or 20) else max(outcomes, key=share_users)
    amount = min(int(balance * int(bet.get("percentage") or 5) / 100), int(bet.get("max_points") or 50000))
    if bet.get("stealth_mode"):
        amount = min(amount, top_points(outcome))  # never the top bet on that side
    if amount < MIN_BET:
        return None
    return outcome, amount


def bet_delay(event, bet):
    """Seconds after the prediction opened at which to bet."""
    window = float(event.get("prediction_window_seconds") or 0)
    delay = float(bet.get("delay") or 0)
    mode = str(bet.get("delay_mode") or "FROM_END").upper()
    if mode == "FROM_START":
        return min(delay, window)
    if mode == "PERCENTAGE":
        return window * max(min(delay, 1), 0)
    return max(window - delay, 0)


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

    def __init__(self, store, settings, on_log, on_points, on_subs, on_status=None, on_drops=None, on_claimed=None,
                 on_watch=None, on_manual=None):
        """store: load() -> {access_token, refresh_token, device_id, user_id, login}, save(dict).
        settings: () -> dict of the twitch_* switches. on_log(message, channel). on_points(login, channel,
        balance, reason, event). on_subs(subs, first_sync). on_status()."""
        self.store, self.settings = store, settings
        self.on_log, self.on_points, self.on_subs = on_log, on_points, on_subs
        self.on_status = on_status or (lambda: None)
        self.on_drops = on_drops or (lambda snapshot: None)  # campaigns and progress, for the pages
        self.on_claimed = on_claimed or (lambda entries, quiet: None)  # drop history entries
        self.on_watch = on_watch or (lambda channel, text: None)  # started watching a channel for a drop
        self.campaigns = {}  # id -> parse_campaign dict with progress
        self.drop_target = None  # (Channel, campaign id) being watched for a drop
        self._extra = {}  # channel id -> Channel watched for drops but not followed
        self._manual = {}  # channel login -> Channel added with Add link on the Main menu
        self.on_manual = on_manual  # (channel login, seconds watched): time on an Add link channel
        self._skip_until = {}  # channel id -> monotonic time: no drop progress there, leave it alone
        self._drop_watch = {"channel": "", "since": 0.0, "progress_at": 0.0}
        self._drops_at = self._target_at = 0.0
        self.searching = False  # Start queue pressed: looking for the drop channel
        self._said = set()
        self._claim_said = {}  # drop id -> last thing logged about its claim
        self._history_synced = False
        self._drops_synced = ""
        self._drops_error = ""
        self._drops_summary = ""
        self._drop_games, self._drop_games_at = {}, 0.0
        self._stop = threading.Event()
        self._lock = threading.RLock()
        self.channels = {}  # id -> Channel
        self.state, self.error = "starting", ""
        self.watching = []
        self.client = None
        self._topics_version = 0
        self._sockets = []
        self._raids = set()
        self._predictions = {}  # event id -> {"event", "timer", "placed", "channel"}
        self._gift_sync_at = 0.0
        self._thread = None
        self._gen = 0  # each (re)start; threads of an older one end

    # ---- life ----------------------------------------------------------------------------

    @property
    def login(self):
        return (self.store.load() or {}).get("login", "")

    def start(self):
        settings = self.settings()
        # like Start queue: the page shows "Starting…" until the first drop channel is chosen
        self.searching = bool(settings.get("twitch_drops", True)) and not settings.get("twitch_drops_paused", False)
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
        self._drops_at = time.monotonic() + 3  # the followed channels are loaded: check drops right away
        if self.searching:
            self._report_drops()  # the page shows "Starting…" for Twitch until the channel is chosen
        while not self._stop.is_set():
            now = time.monotonic()
            if now >= self._drops_at:
                self._drops_at = now + DROPS_SYNC_SECONDS
                self._sync_drops()
            if now >= self._target_at:
                self._target_at = now + DROP_TARGET_SECONDS
                try:
                    self._choose_drop_target()
                finally:
                    # at start-up keep looking until the campaigns are known
                    if self.searching and (self._drops_synced or self._drops_error or not self.settings().get("twitch_drops", True)):
                        self.searching = False
                        self._report_drops()
                self._check_manual()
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
            # wake within a second when a refresh asks for a check now
            for _ in range(15):
                if min(self._drops_at, self._target_at) <= time.monotonic() or self._sleep(1):
                    break

    def _check_manual(self):
        """The channels added with Add link: which exist and are live."""
        wanted = [str(e.get("channel") or "").lower() for e in self.settings().get("twitch_manual") or []
                  if str(e.get("account") or "").lower() == self.login.lower() and e.get("channel")]
        if not wanted:
            self._manual = {}
            return
        try:
            found = self._call(self.client.channels_by_login, wanted) or {}
        except tw.SignInNeeded:
            raise
        except Exception:
            return
        manual = {}
        for login in wanted:
            info = found.get(login)
            if not info:
                continue
            c = self._channel(info["id"]) or self._manual.get(login) or Channel(info["id"], info["login"], info["name"])
            c.online = info["live"]
            manual[login] = c
        self._manual = manual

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
        everything = None
        try:
            everything = self._call(self.client.all_subs)
        except tw.SignInNeeded:
            raise
        except Exception:
            everything = None
        gift_ids = {g["id"] for g in found}
        for own in everything or []:
            if own["kind"] == "gift" or own["id"] in gift_ids:
                continue
            ends = _iso_utc(str(own["ends_at"]).replace("Z", "+00:00"))
            if ends:
                # one entry per subscription (its id stays the same when it renews)
                subs.append({
                    "key": f"twitch|{self.login}|{own['channel'].lower()}|{own['kind']}|{own['id']}",
                    "platform": "twitch", "kind": own["kind"], "account": self.login, "channel": own["channel"],
                    "tier": own["tier"], "gifter": "", "received_at": "" if first else _now_iso(), "ends_at": ends,
                    "renews": own.get("renews", False), "source": "twitch", "update": True,
                })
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
        for sub in [n for n in new if n.get("kind", "gift") == "gift"]:
            self._log(f"🎁 [{self.login}] {sub['tier'] or 'Sub'} Gift Sub from {sub['gifter'] or 'Anonymous'} "
                      f"for {sub['channel']}, ends at {sub['ends_at'][:16].replace('T', ' ')} UTC", sub["channel"])
        if first:
            saved["subs_synced"] = True
            self.store.save(saved)

    # ---- websockets ----------------------------------------------------------------------

    def _topics(self):
        uid = self.client.user_id
        topics = [f"community-points-user-v1.{uid}", f"user-subscribe-events-v1.{uid}", f"onsite-notifications.{uid}",
                  f"predictions-user-v1.{uid}", f"user-drop-events.{uid}"]
        with self._lock:
            for cid in self.channels:
                topics += [f"video-playback-by-id.{cid}", f"raid.{cid}", f"community-moments-channel-v1.{cid}",
                           f"predictions-channel-v1.{cid}"]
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
            elif name == "predictions-channel-v1":
                self._prediction_event(ids, kind, data.get("event") or {})
            elif name == "predictions-user-v1":
                self._prediction_result(kind, data.get("prediction") or {})
            elif name == "user-drop-events":
                self._drop_message(kind, data)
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
            if self.drop_target and self.drop_target[0].id == c.id:
                self._target_at = 0  # the drop channel left: find the next one now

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

    # ---- predictions -----------------------------------------------------------------------

    def _prediction_event(self, cid, kind, event):
        event_id = event.get("id")
        c = self._channel(cid)
        if not event_id or not c or kind not in ("event-created", "event-updated"):
            return
        with self._lock:
            entry = self._predictions.setdefault(event_id, {"event": event, "timer": None, "placed": None, "channel": c})
            entry["event"] = event
            if len(self._predictions) > 200:
                for old in list(self._predictions)[:50]:
                    self._predictions.pop(old, None)
        status = event.get("status")
        if status != "ACTIVE":
            if entry["timer"] and not entry["placed"]:
                entry["timer"].cancel()
            return
        if entry["timer"] or not self.settings().get("twitch_predictions", True):
            return
        bet = self.settings().get("twitch_bet") or {}
        try:
            opened = datetime.fromisoformat(str(event.get("created_at")).replace("Z", "+00:00")).timestamp()
        except ValueError:
            opened = time.time()
        wait = max(0.0, opened + bet_delay(event, bet) - time.time())
        entry["timer"] = threading.Timer(wait, self._place_bet, args=(event_id,))
        entry["timer"].daemon = True
        entry["timer"].start()
        self._log(f"🔮 {c.name}: prediction \"{event.get('title', '')}\" opened, betting in {int(wait)}s.", c)

    def _place_bet(self, event_id):
        if self._stop.is_set():
            return
        entry = self._predictions.get(event_id) or {}
        event, c = entry.get("event") or {}, entry.get("channel")
        settings = self.settings()
        if not c or event.get("status") != "ACTIVE" or entry.get("placed") or not settings.get("twitch_predictions", True):
            return
        if not c.online:
            self._log(f"🔮 {c.name}: skipped the prediction, the stream is offline.", c)
            return
        choice = choose_bet(event, c.balance, settings.get("twitch_bet") or {})
        if not choice:
            self._log(f"🔮 {c.name}: skipped \"{event.get('title', '')}\" (too few points or no clear side).", c)
            return
        outcome, amount = choice
        try:
            self._call(self.client.make_prediction, event_id, outcome["id"], amount)
        except tw.SignInNeeded:
            raise
        except Exception as exc:
            self._log(f"🔮 {c.name}: prediction failed: {exc}", c)
            return
        entry["placed"] = {"outcome": outcome.get("title", ""), "points": amount}
        title = outcome.get("title", "")
        self._log(f"🍀 {c.name}: placed {amount:,} points on {title} - \"{event.get('title', '')}\".", c)
        self.on_points(self.login, c.login, c.balance or 0, "Prediction", ("prediction", f"Prediction made: {amount} on {title}"))

    def _prediction_result(self, kind, prediction):
        if kind != "prediction-result":
            return
        result = prediction.get("result") or {}
        c = self._channel(prediction.get("channel_id"))
        if not c or not result.get("type"):
            return
        spent = int(prediction.get("points") or 0)
        won = int(result.get("points_won") or 0)
        kind = str(result["type"]).upper()
        if kind == "WIN":
            text, marker = f"WIN: +{won - spent}", "win"
        elif kind == "LOSE":
            text, marker = f"LOSE: -{spent}", "lose"
        else:
            text, marker = "REFUND", None
        self._log(f"📊 {c.name}: prediction result {text}.", c)
        if marker:
            balance = (c.balance or 0) + (won if kind == "WIN" else 0)
            c.balance = balance
            self.on_points(self.login, c.login, balance, "Prediction", (marker, text))

    # ---- drops ---------------------------------------------------------------------------

    def _drop_game_channels(self):
        """One live channel with drops on for every game that has one, so every running campaign is found."""
        if time.monotonic() >= self._drop_games_at:
            try:
                self._drop_games = self._call(self.client.drop_game_channels) or {}
                self._drop_games_at = time.monotonic() + DROP_GAMES_SECONDS
            except tw.SignInNeeded:
                raise
            except Exception as exc:
                self._drop_games_at = time.monotonic() + 5 * 60
                self._log(f"[{self.login}] Couldn't list the Twitch streams with drops: {exc}")
        return list(self._drop_games.values())

    def _sync_drops(self):
        settings = self.settings()
        if not settings.get("twitch_drops", True):
            with self._lock:
                self.campaigns, self.drop_target = {}, None
            self._report_drops()
            return
        try:
            with self._lock:
                live_ids = [c.id for c in self.channels.values() if c.online]
            games = list(settings.get("auto_add_games") or [])
            campaigns = self._call(self.client.drop_campaigns, live_ids + self._drop_game_channels(), games)
        except tw.SignInNeeded:
            raise
        except Exception as exc:
            self._drops_error = str(exc)
            self._log(f"[{self.login}] Couldn't check Twitch drops: {exc}")
            self._report_drops()
            return
        try:
            progress, claimed = self._call(self.client.drop_inventory)
        except tw.SignInNeeded:
            raise
        except Exception as exc:
            # without progress the campaigns still show; claiming waits for the next check
            progress, claimed = {}, []
            self._log(f"[{self.login}] Couldn't read Twitch drop progress: {exc}")
        self._drops_error = ""
        counts = getattr(self.client, "last_dashboard", None)
        summary = ", ".join(f"{n} {s.lower()}" for s, n in sorted((counts or {}).items()))
        if summary and summary != self._drops_summary:
            self._drops_summary = summary
            self._log(f"📦 [{self.login}] Twitch lists drop campaigns: {summary}.")
        now = _now_iso()
        fresh = {}
        for c in campaigns:
            if c["ends_at"] and c["ends_at"][:19] <= now:
                continue
            for d in c["drops"]:
                got = progress.get(d["id"])
                if got:
                    d.update(current=got["current"], claimed=got["claimed"], instance_id=got["instance_id"])
            fresh[c["id"]] = c
        with self._lock:
            self.campaigns = fresh
            self._drops_synced = datetime.now(timezone.utc).isoformat()
        self._target_at = 0  # pick the drop channel again now that the campaigns are known
        if claimed and not self._history_synced:
            self._history_synced = True
            benefits = {b["id"]: (c, b) for c in campaigns for d in c["drops"] for b in d["benefits"] if b["id"]}
            self.on_claimed([self._history_entry(e, benefits) for e in claimed], True)
        for c in fresh.values():
            if not c["connected"] and open_drops(c) and c["id"] not in self._said and self._wants_game(c, settings):
                self._said.add(c["id"])
                self._log(f"🔗 [{self.login}] {c['game']}: link your account for \"{c['name']}\" first"
                          + (f" ({c['link_url']})." if c["link_url"] else "."))
        self._claim_ready()
        self._report_drops()

    def _wants_game(self, campaign, settings):
        games = [str(g).lower() for g in settings.get("auto_add_games") or []]
        return settings.get("twitch_drops_all", False) or (campaign.get("game") or "").lower() in games

    def _history_entry(self, event, benefits=None):
        """A claimed reward from the inventory, filled in from its campaign when that is still listed."""
        entry = {"key": f"twitch|{self.login}|{event['id']}", "platform": "twitch", "account_id": f"twitch:{self.login}",
                 "account": self.login, "reward": event["name"], "image": event["image"], "campaign_id": "",
                 "campaign": event["name"], "game": event["game"], "game_image": "", "claimed_at": event["at"],
                 "campaign_starts_at": "", "campaign_ends_at": "", "by_miner": False}
        found = (benefits or {}).get(event["id"])
        if found:
            c, b = found
            entry.update(reward=b["name"] or entry["reward"], image=b["image"] or entry["image"], campaign_id=c["id"],
                         campaign=c["name"] or entry["campaign"], game=c["game"] or entry["game"],
                         game_image=box_art(c["game_image"]), campaign_starts_at=c["starts_at"],
                         campaign_ends_at=c["ends_at"])
        return entry

    def _claim_ready(self):
        with self._lock:
            ready = [(c, d) for c in self.campaigns.values() if c["connected"]
                     for d in c["drops"] if d["instance_id"] and not d["claimed"]]
        for c, d in ready:
            try:
                ok = self._call(self.client.claim_drop, d["instance_id"])
            except tw.SignInNeeded:
                raise
            except Exception as exc:
                self._log(f"[{self.login}] Couldn't claim {d['name']}: {exc}")
                continue
            if not ok:
                status = getattr(self.client, "last_claim_status", "") or "no answer"
                if self._claim_said.get(d["id"]) != status:
                    self._claim_said[d["id"]] = status
                    self._log(f"📦 [{self.login}] Twitch didn't hand out {d['name']} yet ({status}); trying again soon.")
                continue
            d["claimed"] = True
            reward = ", ".join(b["name"] for b in d["benefits"]) or d["name"]
            self._log(f"🎁 [{self.login}] Claimed {reward} - {c['game']} ({c['name']}).")
            now = datetime.now(timezone.utc).isoformat()
            image = d["benefits"][0]["image"] if d["benefits"] else ""
            entries = [{"key": f"twitch|{self.login}|{b['id'] or d['id']}", "platform": "twitch",
                        "account_id": f"twitch:{self.login}", "account": self.login, "reward": b["name"],
                        "image": b["image"] or image, "campaign_id": c["id"], "campaign": c["name"], "game": c["game"],
                        "game_image": box_art(c["game_image"]), "claimed_at": now, "campaign_starts_at": c["starts_at"],
                        "campaign_ends_at": c["ends_at"], "by_miner": True}
                       for b in (d["benefits"] or [{"id": d["id"], "name": d["name"], "image": ""}])]
            self.on_claimed(entries, False)
        if ready:
            self._report_drops()
        self._retry_pending_claims()

    def _retry_pending_claims(self):
        """A drop watched to the end but not claimed yet: Twitch gives its claim id a little later, so check the
        inventory again soon instead of waiting for the next full check (and keep watching for other drops)."""
        with self._lock:
            pending = [(c, d) for c in self.campaigns.values() for d in c["drops"]
                       if not d["claimed"] and not d["subs"] and d["required"] > 0 and d["current"] >= d["required"]]
        for c, d in pending:
            if d["id"] not in self._claim_said:
                self._claim_said[d["id"]] = ""
                why = "" if c["connected"] else " Link your account for it first."
                self._log(f"📦 [{self.login}] {c['game']}: {d['name']} is fully watched; waiting for Twitch to let "
                          f"it be claimed.{why}")
        if pending:
            self._drops_at = min(self._drops_at, time.monotonic() + CLAIM_RETRY_SECONDS)

    def _drop_message(self, kind, data):
        drop_id = str(data.get("drop_id") or "")
        with self._lock:
            found = [(c, d) for c in self.campaigns.values() for d in c["drops"] if d["id"] == drop_id]
        if kind == "drop-progress" and found:
            c, d = found[0]
            current = int(data.get("current_progress_min") or 0)
            required = int(data.get("required_progress_min") or d["required"])
            before, d["current"], d["required"] = d["current"], current, required or d["required"]
            self._drop_watch["progress_at"] = time.monotonic()
            target = self._channel(data.get("channel_id")) or self._extra.get(str(data.get("channel_id")))
            if current != before and (current % 10 == 0 or current >= d["required"] or before == 0):
                done = sum(1 for x in c["drops"] if x["claimed"] or x["current"] >= x["required"])
                self._log(f"📦 {target.name if target else c['game']}: {c['game']}: {d['name']}: "
                          f"{current}/{d['required']} min ({done}/{len(c['drops'])} drops)", target)
            if current >= d["required"]:
                self._drops_at = min(self._drops_at, time.monotonic() + 30)  # its claim id comes with the inventory
            self._report_drops()
        elif kind == "drop-claim":
            instance = data.get("drop_instance_id")
            if found and instance:
                found[0][1]["instance_id"] = instance
                self._claim_ready()
            else:
                self._drops_at = min(self._drops_at, time.monotonic() + 10)

    def _choose_drop_target(self):
        """The channel to watch for drops, per campaign in priority order:
        1. a followed channel streaming the game with drops on (the current one, else the most viewers);
           when Twitch's list of drop streams can't be checked, any followed channel streaming the game
        2. if the campaign may run anywhere: the biggest stream with drops on
        3. nothing found and the mode isn't "followed only": the rest in order, on the biggest stream
           (checked again every few minutes, so a campaign higher up takes over when it can run)
        """
        settings = self.settings()
        if not settings.get("twitch_drops", True) or settings.get("twitch_drops_paused", False):
            if self.drop_target:
                self._set_drop_target(None)
            return
        with self._lock:
            campaigns = dict(self.campaigns)
            followed_live = [c for c in self.channels.values() if c.online]
        wanted = wanted_campaigns(campaigns, settings)
        if not wanted:
            self._set_drop_target(None)
            return
        now = time.monotonic()
        try:
            games = self._call(self.client.stream_games, [c.id for c in followed_live], True) if followed_live else {}
        except tw.SignInNeeded:
            raise
        except Exception:
            games = {}
        viewers = {}
        for c in followed_live:
            if c.id in games:
                c.game_id, c.game = games[c.id][0], games[c.id][1]
                viewers[c.id] = games[c.id][2] if len(games[c.id]) > 2 else 0
        current = self.drop_target[0].id if self.drop_target else ""
        streams = {}  # game name: live streams with drops on, most viewers first (None: couldn't check)

        def drop_streams(game):
            if game not in streams:
                try:
                    streams[game] = self._call(self.client.drop_streams, game, 100)
                except tw.SignInNeeded:
                    raise
                except Exception:
                    streams[game] = None
            return streams[game]

        for campaign, anywhere in wanted:
            allowed = {a["id"] for a in campaign["allowed"]} if campaign["allowed"] is not None else None
            on_game = [c for c in followed_live if c.game_id == campaign["game_id"]
                       and (allowed is None or c.id in allowed) and self._skip_until.get(c.id, 0) <= now]
            order = lambda c: (c.id != current, -viewers.get(c.id, 0), -(c.balance or 0))
            if on_game:
                listed = drop_streams(campaign["game"]) if allowed is None else None
                # a full page may leave out smaller channels: then a followed one counts as unknown, not off
                enabled = {s["id"] for s in listed} if listed is not None and len(listed) < 100 else None
                sure = [c for c in on_game if allowed is not None or enabled is None or c.id in enabled]
                if sure:
                    self._set_drop_target(sorted(sure, key=order)[0], campaign, "a channel you follow")
                    return
            if anywhere:
                found = self._find_drop_channel(campaign, allowed, current, now)
                if found:
                    self._set_drop_target(found[0], campaign, found[1])
                    return
        if drops_mode(settings) == "auto":
            for campaign, anywhere in wanted:
                if anywhere:
                    continue
                allowed = {a["id"] for a in campaign["allowed"]} if campaign["allowed"] is not None else None
                found = self._find_drop_channel(campaign, allowed, current, now)
                if found:
                    self._set_drop_target(found[0], campaign, f"{found[1]}; nothing else to farm")
                    return
        self._set_drop_target(None)

    def _find_drop_channel(self, campaign, allowed, current, now):
        """(channel, why) for the biggest stream with drops on for a campaign, or None."""
        try:
            if allowed is not None:
                ids = [a["id"] for a in campaign["allowed"]][:100]
                games = self._call(self.client.stream_games, ids, True)
                names = {a["id"]: a for a in campaign["allowed"]}
                options = [{"id": i, "login": names[i]["login"], "name": names[i]["name"],
                            "viewers": info[2] if len(info) > 2 else 0}
                           for i, info in games.items() if info[0] == campaign["game_id"]]
            else:
                options = self._call(self.client.drop_streams, campaign["game"], 100)
        except tw.SignInNeeded:
            raise
        except Exception:
            return None
        options = [o for o in options or [] if self._skip_until.get(o["id"], 0) <= now]
        if not options:
            return None
        options.sort(key=lambda o: (o["id"] != current, -o["viewers"]))
        pick = options[0]
        c = self._channel(pick["id"]) or self._extra.get(pick["id"]) or Channel(pick["id"], pick["login"], pick["name"])
        c.went_live()
        c.game_id, c.game = campaign["game_id"], campaign["game"]
        if pick["id"] not in self.channels:
            self._extra = {pick["id"]: c}
        return c, f"top stream, {pick['viewers']:,} viewers" if pick["viewers"] else "a channel with drops on"

    def _set_drop_target(self, channel, campaign=None, why=""):
        old = self.drop_target
        if channel is None:
            if old:
                self._log(f"📦 [{self.login}] No Twitch drops to watch right now.")
            self.drop_target = None
        elif self.settings().get("twitch_drops_paused", False):
            return  # Stop queue was pressed while this channel was being found
        else:
            self.drop_target = (channel, campaign["id"])
            if not old or old[0].id != channel.id or old[1] != campaign["id"]:
                drop = open_drops(campaign)
                self._log(f"📦 [{self.login}] Watching {channel.name}{f' ({why})' if why else ''} for "
                          f"{campaign['game']}: {drop[0]['name'] if drop else campaign['name']}.", channel)
                self._drop_watch = {"channel": channel.id, "since": time.monotonic(), "progress_at": time.monotonic()}
                if not old or old[0].id != channel.id:  # a new channel, not just the next campaign on it
                    try:
                        self.on_watch(channel.name, f"{campaign['game']}: {drop[0]['name'] if drop else campaign['name']}")
                    except Exception as exc:
                        self._log(f"[{self.login}] Couldn't send the watching notification: {exc}")
        self._report_drops()

    def _check_drop_stuck(self):
        """Twitch sends progress every minute; none for a long while means this channel doesn't count."""
        target = self.drop_target
        if not target:
            return
        now = time.monotonic()
        if now - max(self._drop_watch["since"], self._drop_watch["progress_at"]) > DROP_STUCK_SECONDS:
            channel = target[0]
            self._skip_until[channel.id] = now + 60 * 60
            self._log(f"📦 [{self.login}] No drop progress on {channel.name}, trying another channel.", channel)
            self.drop_target = None
            self._target_at = 0  # choose again now

    def skip_drop_channel(self):
        """Skip creator: leave the drop channel for half an hour and pick another. Its name, or "" when none."""
        target = self.drop_target
        if not target:
            return ""
        channel = target[0]
        self._skip_until[channel.id] = time.monotonic() + 30 * 60
        self._log(f"📦 [{self.login}] Skipped {channel.name} for drops (30 minutes).", channel)
        self.drop_target = None
        self._target_at = 0
        self._report_drops()
        return channel.name

    def drops_paused(self, paused):
        """Stop queue leaves the drop channel at once; Start queue picks one from the known campaigns
        right away and checks Twitch for news after that."""
        if paused:
            self.searching = False
            if self.drop_target:
                self._set_drop_target(None)
            else:
                self._report_drops()
        else:
            self.searching = bool(self.campaigns)
            self._target_at = 0
            self._drops_at = min(self._drops_at, time.monotonic() + 30)
            self._report_drops()

    def drops_changed(self):
        """Settings changed: check campaigns and the drop channel again soon."""
        self._drops_at = min(self._drops_at, time.monotonic() + 2)
        self._target_at = 0

    def drops_snapshot(self):
        settings = self.settings()
        with self._lock:
            target = self.drop_target
            ranked = wanted_campaigns(self.campaigns, settings)
            wanted = {c["id"]: anywhere for c, anywhere in ranked}
            priority = {c["id"]: i + 1 for i, (c, _a) in enumerate(ranked)}
            out = []
            now = _now_iso()
            for c in self.campaigns.values():
                # wanted: farmed when a channel fits; anywhere: also on channels you don't follow
                out.append({**c, "drops": [dict(d) for d in c["drops"]],
                            "watching": target[0].name if target and target[1] == c["id"] else "",
                            "wanted": c["id"] in wanted and settings.get("twitch_drops", True),
                            "anywhere": bool(wanted.get(c["id"])),
                            "added": c["id"] in (settings.get("twitch_added_drops") or []),
                            "priority": priority.get(c["id"], 0),
                            "cares": cares_about(c, settings),
                            "upcoming": bool(c["starts_at"]) and c["starts_at"][:19] > now})
        out.sort(key=lambda c: c["ends_at"] or "9999")
        return {"login": self.login, "campaigns": out, "target": target[0].name if target else "",
                "searching": self.searching and not target,
                "synced": self._drops_synced, "error": self._drops_error}

    def _report_drops(self):
        try:
            self.on_drops(self.drops_snapshot())
        except Exception:
            pass

    # ---- watching ------------------------------------------------------------------------

    def _pick(self):
        """What to watch: the drop channel first, then channels added with Add link, then an open watch
        streak, then the most points."""
        streaks = self.settings().get("twitch_watch_streaks", True)
        target = self.drop_target[0] if self.drop_target else None
        manual = [c for c in self._manual.values() if c.online and not (target and c.id == target.id)]
        taken = {c.id for c in manual} | ({target.id} if target else set())
        with self._lock:
            live = [c for c in self.channels.values() if c.online and c.points_enabled and c.id not in taken]

        def key(c):
            open_streak = streaks and not c.streak_done and c.watched < STREAK_SECONDS
            return (0 if open_streak else 1, -(c.balance or 0), c.login)

        picked = sorted(live, key=key)
        if not self.settings().get("twitch_points", True):
            picked = []
        picked = manual + picked
        if target and target.online:
            picked.insert(0, target)
        return picked[:SLOTS]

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
                        if c.login.lower() in self._manual and self.on_manual:
                            self.on_manual(c.login.lower(), WATCH_SECONDS)
                except tw.SignInNeeded as exc:
                    try:
                        self._refresh()
                    except tw.SignInNeeded:
                        self._set_state("sign_in", str(exc))
                        self._log(f"[{self.login}] {exc}")
                        return
                except Exception:
                    c.playlist = ""  # a new token and playlist next round
            self._check_drop_stuck()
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
        for_drops = bool(self.drop_target and self.drop_target[0].id == c.id)
        self.client.watch_segments(c.playlist, c.seen, every_segment=for_drops)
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
