"""Twitch channel points history, gift subscriptions, and importing the old Twitch Channel Points Miner."""

import base64
import io
import re

from .common import *  # noqa: F401,F403
from core.twitch import importer

POINTS_DIR = os.path.join(DATA_DIR, "twitch", "points")
SUBSCRIPTIONS_FILE = os.path.join(DATA_DIR, "subscriptions.json")
IMPORT_STATE_FILE = os.path.join(DATA_DIR, "twitch", "import_state.json")
SUBSCRIPTIONS_LIMIT = 5000
CHART_POINTS = 800  # most points sent for one line on a chart
DAY_MS = 86_400_000
SAFE_NAME = re.compile(r"[^a-z0-9_]")
ALIAS_MIN_MATCHES = 3  # channels whose balances must agree before an imported account is merged


def _safe(name):
    return SAFE_NAME.sub("_", str(name or "").lower())[:64] or "_"


def _merge(old, new):
    """Join two time-sorted lists, one entry per time stamp (the newer list wins)."""
    joined = {e[0]: e for e in old}
    joined.update({e[0]: e for e in new})
    return [joined[x] for x in sorted(joined)]


def _thin(series, limit=CHART_POINTS):
    """At most `limit` points for a chart; every gain reason other than plain watching is kept."""
    if len(series) <= limit:
        return series
    step = len(series) / limit
    keep = {int(i * step) for i in range(limit)} | {len(series) - 1}
    return [p for i, p in enumerate(series) if i in keep or (len(p) > 2 and p[2] not in ("Watch", ""))]


def _local_midnight_ms(now=None):
    now = (now or datetime.now()).astimezone()
    return int(now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp() * 1000)


def _value_at(series, x):
    """Points a channel had at time x (the last value before it), or None."""
    value = None
    for point in series:
        if point[0] > x:
            break
        value = point[1]
    return value


class PointsMixin:
    """Part of WinUIBackend: the Points and Subscriptions pages."""

    # ---- storage ------------------------------------------------------------------------

    def _points_file(self, account, channel):
        return os.path.join(POINTS_DIR, _safe(account), _safe(channel) + ".json")

    def _read_points(self, account, channel):
        path = self._points_file(account, channel)
        try:
            with open(path, "r", encoding="utf-8") as file:
                data = json.load(file)
            return data.get("series") or [], data.get("events") or []
        except (OSError, ValueError, AttributeError):
            return [], []

    def _write_points(self, account, channel, series, events):
        path = self._points_file(account, channel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        temp = path + ".tmp"
        with open(temp, "w", encoding="utf-8") as file:
            json.dump({"account": account, "channel": channel, "series": series, "events": events}, file,
                      separators=(",", ":"))
        os.replace(temp, path)

    def _points_channels(self):
        """(account, channel) for every channel with a saved history."""
        found = []
        if os.path.isdir(POINTS_DIR):
            for account in sorted(os.listdir(POINTS_DIR)):
                folder = os.path.join(POINTS_DIR, account)
                if not os.path.isdir(folder):
                    continue
                for name in sorted(os.listdir(folder)):
                    if name.endswith(".json"):
                        found.append((account, name[:-5]))
        return found

    def add_points(self, account, channel, points, reason="Watch", event=None):
        """Note a channel's new balance (and an optional chart marker: (kind, text))."""
        now = int(time.time() * 1000)
        with self._points_lock():
            series, events = self._read_points(account, channel)
            if series and series[-1][1] == points and reason == "Watch" and now - series[-1][0] < 3_600_000:
                return
            series.append([now, int(points), reason])
            if event:
                events.append([now, event[0], event[1]])
            self._write_points(account, channel, series, events)

    def _points_lock(self):
        lock = getattr(self, "_points_file_lock", None)
        if lock is None:
            lock = self._points_file_lock = threading.Lock()
        return lock

    # ---- subscriptions -----------------------------------------------------------------

    def _load_subscriptions(self):
        try:
            with open(SUBSCRIPTIONS_FILE, "r", encoding="utf-8") as file:
                data = json.load(file)
            subs = [s for s in data.get("subscriptions") or [] if isinstance(s, dict) and s.get("key")]
        except (OSError, ValueError, AttributeError):
            subs = []
        return subs

    def _save_subscriptions(self, subs):
        os.makedirs(os.path.dirname(SUBSCRIPTIONS_FILE), exist_ok=True)
        temp = SUBSCRIPTIONS_FILE + ".tmp"
        with open(temp, "w", encoding="utf-8") as file:
            json.dump({"subscriptions": subs}, file, indent=1)
        os.replace(temp, SUBSCRIPTIONS_FILE)

    def add_subscriptions(self, new_subs, notify_new=False):
        """Add subscriptions once each (by key). Returns the ones that were new."""
        with self._points_lock():
            subs = self._load_subscriptions()
            known = {s["key"]: s for s in subs}
            added = []
            for sub in new_subs:
                old = known.get(sub["key"])
                if old:
                    if sub.get("received_at") and (not old.get("received_at") or sub["received_at"] < old["received_at"]):
                        old["received_at"] = sub["received_at"]
                    if sub.get("update"):  # your own subs: renewals move the end date
                        old.update(ends_at=sub.get("ends_at") or old.get("ends_at"), renews=sub.get("renews", False),
                                   tier=sub.get("tier") or old.get("tier"))
                    continue
                sub.pop("update", None)
                known[sub["key"]] = sub
                subs.append(sub)
                added.append(sub)
            subs.sort(key=lambda s: s.get("received_at") or s.get("ends_at") or "", reverse=True)
            self._save_subscriptions(subs[:SUBSCRIPTIONS_LIMIT])
        if added:
            try:
                self.emit({"type": "subscriptions"})
            except Exception:
                pass
            if notify_new:
                for sub in added:
                    if sub.get("kind", "gift") == "gift":
                        self._notify_gift_sub(sub)
        return added

    def _notify_gift_sub(self, sub):
        gifter = sub.get("gifter") or "Someone"
        try:
            self._notify("Gift sub received",
                         f"{gifter} gifted you a {sub.get('tier') or 'sub'} to {sub.get('channel')}", "gift_sub")
        except Exception:
            pass

    def subscriptions(self, _payload=None):
        now = datetime.now(timezone.utc).isoformat()
        subs = self._load_subscriptions()
        for sub in subs:
            sub["active"] = bool(sub.get("ends_at")) and sub["ends_at"] > now
        return {"ok": True, "subscriptions": subs}

    # ---- imported account name -> signed-in account ----------------------------------------
    # The old miner's run.py username is only a label: it farms with whatever account its cookies belong to.
    # When an imported account's balances match a signed-in account, its history is moved there.

    def _import_aliases(self):
        return dict(_read_json(IMPORT_STATE_FILE).get("aliases") or {})

    def _twitch_find_alias(self, login):
        """Merge every imported account whose balances match `login`'s. Returns the merged names."""
        login = _safe(login)
        signed_in = {_safe(a.get("login")) for a in (getattr(self.config, "twitch_accounts", None) or [])}
        mine = {}
        for account, channel in self._points_channels():
            if account == login:
                series, _ = self._read_points(account, channel)
                if series:
                    mine[channel] = series[-1][1]
        if len(mine) < ALIAS_MIN_MATCHES:
            return []
        merged = []
        for other in sorted({a for a, _ in self._points_channels()} - signed_in - {login}):
            matches = common = 0
            for channel, balance in mine.items():
                series, _ = self._read_points(other, channel)
                if not series:
                    continue
                common += 1
                old = series[-1][1]
                if abs(balance - old) <= max(500, old * 0.02):
                    matches += 1
            if matches >= ALIAS_MIN_MATCHES and matches * 10 >= common * 7:
                self._merge_points_account(other, login)
                merged.append(other)
            else:
                said = self.__dict__.setdefault("_alias_said", set())
                if (other, login) not in said:
                    said.add((other, login))
                    self._log(f"Twitch import: {other} kept apart from {login}, balances match on "
                              f"{matches} of {common} shared channel(s).", "Points", "", platform="twitch")
        if merged:
            self._log(f"Twitch import: history of {', '.join(merged)} belongs to {login}, merged into it.", "Points", "", platform="twitch")
            try:
                self.emit({"type": "points"})
                self.emit({"type": "subscriptions"})
            except Exception:
                pass
        return merged

    def _merge_points_account(self, source, target):
        with self._points_lock():
            for account, channel in self._points_channels():
                if account != source:
                    continue
                series, events = self._read_points(source, channel)
                old_series, old_events = self._read_points(target, channel)
                self._write_points(target, channel, _merge(series, old_series), _merge(events, old_events))
                try:
                    os.remove(self._points_file(source, channel))
                except OSError:
                    pass
            try:
                os.rmdir(os.path.join(POINTS_DIR, source))
            except OSError:
                pass
            subs, by_key = [], {}
            for sub in self._load_subscriptions():
                if sub.get("platform") == "twitch" and sub.get("account") == source:
                    sub["account"] = target
                    sub["key"] = sub["key"].replace(f"twitch|{source}|", f"twitch|{target}|", 1)
                old = by_key.get(sub["key"])
                if old:
                    if sub.get("received_at") and (not old.get("received_at") or sub["received_at"] < old["received_at"]):
                        old["received_at"] = sub["received_at"]
                    continue
                by_key[sub["key"]] = sub
                subs.append(sub)
            self._save_subscriptions(subs)
            state = _read_json(IMPORT_STATE_FILE)
            aliases = dict(state.get("aliases") or {})
            aliases[source] = target
            for name, to in list(aliases.items()):
                if to == source:
                    aliases[name] = target
            state["aliases"] = aliases
            _write_json(IMPORT_STATE_FILE, state)
        lock = getattr(self, "_lock", None)
        if lock is not None and hasattr(self, "_drop_history"):
            with lock:
                changed = False
                for entry in self._drop_history:
                    if entry.get("platform") == "twitch" and entry.get("account") == source:
                        entry["account"], entry["account_id"] = target, f"twitch:{target}"
                        entry["key"] = str(entry.get("key", "")).replace(f"twitch|{source}|", f"twitch|{target}|", 1)
                        changed = True
                if changed:
                    self._save_drop_history()

    # ---- pages ---------------------------------------------------------------------------

    def points_overview(self, payload=None):
        """Every channel's balance and today's gain, and the total over time for the chart."""
        payload = payload or {}
        days = int(payload.get("days") or 30)
        now = int(time.time() * 1000)
        midnight = _local_midnight_ms()
        month_start = int(datetime.now().astimezone().replace(day=1, hour=0, minute=0, second=0,
                                                               microsecond=0).timestamp() * 1000)
        start = 0 if days <= 0 else midnight - (days - 1) * DAY_MS
        rows, total_by_day, streaks = [], {}, 0
        first_day = None
        for account, channel in self._points_channels():
            series, events = self._read_points(account, channel)
            if not series:
                continue
            points = series[-1][1]
            before_today = _value_at(series, midnight - 1)
            today = points - before_today if before_today is not None else 0
            streaks += sum(1 for p in series if p[0] >= month_start and len(p) > 2 and p[2] == "Watch Streak")
            rows.append({"account": account, "channel": channel, "points": points, "today": today,
                         "last_seen": series[-1][0], "platform": "twitch",
                         "streak": any(p[0] >= midnight and len(p) > 2 and p[2] == "Watch Streak" for p in series)})
            # the channel's balance at the end of every day, carried forward
            day_from = max(start, series[0][0] - series[0][0] % DAY_MS) if days > 0 else series[0][0]
            first_day = day_from if first_day is None else min(first_day, day_from)
            index, value = 0, None
            day = midnight - ((midnight - day_from) // DAY_MS) * DAY_MS
            while day <= midnight:
                end = day + DAY_MS - 1
                while index < len(series) and series[index][0] <= end:
                    value = series[index][1]
                    index += 1
                if value is not None:
                    total_by_day[day] = total_by_day.get(day, 0) + value
                day += DAY_MS
        rows.sort(key=lambda r: r["points"], reverse=True)
        chart = [[day, total_by_day[day]] for day in sorted(total_by_day)]
        return {"ok": True, "channels": rows, "chart": _thin(chart),
                "total": sum(r["points"] for r in rows), "today": sum(r["today"] for r in rows),
                "streaks_month": streaks, "now": now}

    def points_channel(self, payload):
        """One channel's balance over time with its markers (streaks, predictions, raids)."""
        account, channel = (payload or {}).get("account"), (payload or {}).get("channel")
        if not channel:
            return {"ok": False, "error": "No channel given"}
        days = int((payload or {}).get("days") or 30)
        series, events = self._read_points(account or "", channel)
        if days > 0:
            since = _local_midnight_ms() - (days - 1) * DAY_MS
            series = [p for p in series if p[0] >= since]
            events = [e for e in events if e[0] >= since]
        return {"ok": True, "account": account, "channel": channel, "series": _thin(series), "events": events[-500:]}

    def points_predictions(self, _payload=None):
        """Predictions made, won and lost on every channel, newest first."""
        found = []
        for account, channel in self._points_channels():
            _series, events = self._read_points(account, channel)
            for x, kind, text in events:
                if kind in ("prediction", "win", "lose"):
                    found.append({"x": x, "kind": kind, "text": text, "channel": channel, "account": account})
        found.sort(key=lambda e: e["x"], reverse=True)
        won = sum(1 for e in found if e["kind"] == "win")
        lost = sum(1 for e in found if e["kind"] == "lose")
        # a result counts as made too: history imported from the old miner can have the result alone
        made = max(sum(1 for e in found if e["kind"] == "prediction"), won + lost)
        return {"ok": True, "predictions": found[:300], "won": won, "lost": lost, "made": made}

    # ---- import --------------------------------------------------------------------------

    def twitch_import(self, payload):
        """Import a zip of the old miner's folder. Runs in the background; the result comes as an event."""
        payload = payload or {}
        source = None
        if payload.get("zip_b64"):
            try:
                source = io.BytesIO(base64.b64decode(payload["zip_b64"], validate=False))
            except (ValueError, TypeError):
                return {"ok": False, "error": "The upload was damaged. Try again."}
        elif payload.get("path"):
            source = str(payload["path"])
            if not os.path.isfile(source):
                return {"ok": False, "error": "File not found."}
        else:
            return {"ok": False, "error": "No zip given."}
        if getattr(self, "_import_running", False):
            return {"ok": False, "error": "An import is already running."}
        self._import_running = True
        threading.Thread(target=self._run_twitch_import, args=(source,), name="twitch-import", daemon=True).start()
        return {"ok": True, "started": True}

    def _run_twitch_import(self, source):
        try:
            summary = self.import_twitch_zip(source)
            self._log(summary["text"], "Points", "", platform="twitch")
            self.emit({"type": "twitch_import", "ok": True, **summary})
        except importer.ImportError_ as exc:
            self.emit({"type": "twitch_import", "ok": False, "error": str(exc)})
        except Exception as exc:
            debug_print(f"DEBUG: Twitch import failed: {exc}")
            self.emit({"type": "twitch_import", "ok": False, "error": f"Import failed: {exc}"})
        finally:
            self._import_running = False

    def import_twitch_zip(self, source):
        found = importer.read_zip(source)
        run = importer.parse_run_py(found["run_py"])
        default_account = run.get("username") or ""
        aliases = self._import_aliases()
        channels = points = events = 0
        accounts = set()
        with self._points_lock():
            for (account, channel), data in found["analytics"].items():
                account = account or default_account or "twitch"
                account = aliases.get(_safe(account), account)
                series, notes = importer.parse_analytics(data)
                if not series and not notes:
                    continue
                old_series, old_events = self._read_points(account, channel)
                merged = _merge(old_series, series)
                merged_events = _merge(old_events, notes)
                points += len(merged) - len(old_series)
                events += len(merged_events) - len(old_events)
                self._write_points(account, channel, merged, merged_events)
                channels += 1
                accounts.add(account)
        subs, drops = [], []
        for account, texts in found["logs"].items():
            name = account or default_account
            got_subs, got_drops = importer.parse_logs(aliases.get(_safe(name), name), texts)
            subs += got_subs
            drops += got_drops
            accounts.add(account)
        new_subs = self.add_subscriptions(subs)
        for sub in new_subs:
            accounts.add(sub.get("account") or "")
        new_drops = self._add_drop_entries(drops)
        # settings only when run.py changed since the last import, so a re-import keeps what you changed here
        settings = []
        wanted = {"streamer": run.get("streamer") or {}, "bet": run.get("bet") or {}}
        fingerprint = json.dumps(wanted, sort_keys=True, default=str)
        for login in [a.get("login") for a in (getattr(self.config, "twitch_accounts", None) or [])]:
            if login:
                self._twitch_find_alias(login)
        state = _read_json(IMPORT_STATE_FILE)
        if wanted["streamer"] or wanted["bet"]:
            if state.get("settings") != fingerprint:
                settings = self._apply_imported_settings(run)
                state["settings"] = fingerprint
        state["last_import"] = datetime.now(timezone.utc).isoformat()
        _write_json(IMPORT_STATE_FILE, state)
        if not (points or events or new_subs or new_drops or settings):
            text = f"Twitch import: nothing new ({channels} channel(s) already up to date)."
            try:
                self.emit({"type": "points"})
            except Exception:
                pass
            return {"text": text, "channels": channels, "points": 0, "events": 0, "subscriptions": 0, "drops": 0,
                    "settings": [], "accounts": sorted(a for a in accounts if a)}
        parts = [f"{channels} channel(s) with {points:,} new point record(s)"]
        if new_subs:
            parts.append(f"{len(new_subs)} gift sub(s)")
        if new_drops:
            parts.append(f"{new_drops} claimed drop(s)")
        if settings:
            parts.append("settings")
        text = "Twitch import: " + ", ".join(parts) + "."
        try:
            self.emit({"type": "points"})
        except Exception:
            pass
        return {"text": text, "channels": channels, "points": points, "events": events,
                "subscriptions": len(new_subs), "drops": new_drops, "settings": settings,
                "accounts": sorted(a for a in accounts if a)}

    def _apply_imported_settings(self, run):
        """Copy the old miner's switches and bet strategy. Returns the names that were set."""
        streamer, bet = run.get("streamer") or {}, run.get("bet") or {}
        mapping = {"make_predictions": "twitch_predictions", "follow_raid": "twitch_follow_raids",
                   "watch_streak": "twitch_watch_streaks", "claim_moments": "twitch_bonus_chests"}
        changed = []
        with self._lock:
            for old, new in mapping.items():
                if isinstance(streamer.get(old), bool):
                    setattr(self.config, new, streamer[old])
                    changed.append(new)
            chat = streamer.get("chat")
            if isinstance(chat, str):
                self.config.twitch_chat = chat.upper() != "NEVER"
                changed.append("twitch_chat")
            if bet:
                from core.config import _bet
                merged = dict(self.config.twitch_bet)
                merged.update({k: v for k, v in bet.items() if v is not None})
                self.config.twitch_bet = _bet(merged)
                changed.append("twitch_bet")
            if changed:
                self.config.save()
        return changed


def _read_json(path):
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2)
    os.replace(tmp, path)
