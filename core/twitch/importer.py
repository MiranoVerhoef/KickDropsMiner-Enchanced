"""Read a zip of the Twitch Channel Points Miner folder (rdavydov v2 and the mpforce1 fork).

Nothing in the zip is run or unpacked to disk: files are read in memory, only the ones we know,
with size limits. run.py is parsed with `ast`, never executed.

What the old miner keeps:
  analytics/<account>/<channel>.json  {"series": [{"x": ms, "y": points, "z": reason}],
                                        "annotations": [{"x": ms, "borderColor": "#..", "label": {"text": ..}}]}
  logs/<account>.log (+ rotated copies) lines like
      18/12/26 11:46:22 - INFO - [update_gift_sub]:  🎁  [miranov] Tier-1 Gift Sub from X for CHANNEL, ends at ISO (in 7 days)
      18/12/26 11:46:22 - INFO - [claim_drop]:  📦  Claim Drop(id=.., name=.., benefit=.., ...)
  run.py  TwitchChannelPointsMiner(username=..., streamer_settings=StreamerSettings(..., bet=BetSettings(...)))
"""
from __future__ import annotations

import ast
import json
import posixpath
import re
import zipfile
from datetime import datetime, timezone

MAX_FILES = 5000
MAX_FILE_BYTES = 64 * 1024 * 1024      # one analytics file or log
MAX_TOTAL_BYTES = 1024 * 1024 * 1024   # everything read from one zip
MAX_RATIO = 200                         # compressed size x this: anything bigger is a zip bomb

# annotation colours the old miner uses
ANNOTATION_KINDS = {"#45c1ff": "streak", "#ffe045": "prediction", "#36b535": "win", "#ff4545": "lose"}

LOG_TIME = re.compile(r"^(\d\d/\d\d(?:/\d\d)?) (\d\d:\d\d:\d\d)\s")
GIFT_SUB = re.compile(
    r"\[(?P<account>[^\]\s]+)\] (?:Tier-(?P<tier>\w+) )?Gift Sub from (?P<gifter>.+?)"
    r"(?: for (?P<channel>[^,]+))?, ends at (?P<ends>[^()]+?)\s*\(in")
DROP_CLAIM = re.compile(r"Claim Drop\((?P<body>.*)\)\s*$")
DROP_CLAIM_LESS = re.compile(r"(?:\]:\s*\S*\s*|^\S+ \S+ - (?:\S+\s+)?)Claim (?P<name>.+?) \((?P<benefit>.+?)\) \d+/\d+")
LOG_MARKERS = (b"Gift Sub from", b"Claim ")  # the only log lines parse_logs reads
DROP_FIELDS = re.compile(r"(\w+)=(.*?)(?=, \w+=|$)")

SETTING_KEYS = {
    "make_predictions", "follow_raid", "claim_drops", "claim_moments", "watch_streak", "community_goals",
    "chat", "points_limit", "weekly_rewards",
}
BET_KEYS = {"strategy", "percentage", "percentage_gap", "max_points", "minimum_points", "stealth_mode",
            "delay_mode", "delay", "filter_condition"}


class ImportError_(ValueError):
    """The zip can't be read; the message is shown to the user."""


def _safe_name(name):
    name = name.replace("\\", "/")
    parts = [p for p in name.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        return None
    return "/".join(parts)


def _strip_root(names):
    """Zips made by right-click > Compress have one folder around everything: look inside it."""
    tops = {n.split("/", 1)[0] for n in names if "/" in n}
    markers = ("analytics/", "logs/", "run.py")
    if any(n.startswith(markers) or n == "run.py" for n in names):
        return ""
    for top in tops:
        if any(n.startswith(f"{top}/{m}") or n == f"{top}/run.py" for n in names for m in markers):
            return top + "/"
    return ""


def read_zip(path_or_file):
    """Return {"analytics": {(account, channel): data}, "logs": {account: [text, ...]}, "run_py": text}."""
    try:
        archive = zipfile.ZipFile(path_or_file)
    except (zipfile.BadZipFile, OSError) as exc:
        raise ImportError_("That isn't a zip file.") from exc
    with archive:
        infos = [i for i in archive.infolist() if not i.is_dir()]
        if len(infos) > MAX_FILES:
            raise ImportError_(f"The zip has more than {MAX_FILES} files.")
        named = {}
        for info in infos:
            name = _safe_name(info.filename)
            if name:
                named[name] = info
        root = _strip_root(list(named))
        found = {"analytics": {}, "logs": {}, "run_py": ""}
        total = 0
        for name, info in sorted(named.items()):
            if not name.startswith(root):
                continue
            rel = name[len(root):]
            kind = None
            if rel.startswith("analytics/") and rel.endswith(".json"):
                kind = "analytics"
            elif rel.startswith("logs/") and ".log" in posixpath.basename(rel):
                kind = "logs"
            elif rel == "run.py":
                kind = "run_py"
            if not kind:
                continue
            if info.file_size > max(info.compress_size, 1) * MAX_RATIO:
                continue
            if kind == "logs":
                # logs can be gigabytes (debug logging): stream them and keep only the lines we parse
                account = posixpath.basename(rel).split(".log", 1)[0].lower()
                with archive.open(info) as raw_log:
                    lines = [line.decode("utf-8", errors="replace") for line in raw_log if any(m in line for m in LOG_MARKERS)]
                found["logs"].setdefault(account, []).append("".join(lines))
                continue
            if info.file_size > MAX_FILE_BYTES:
                continue
            total += info.file_size
            if total > MAX_TOTAL_BYTES:
                raise ImportError_("The zip is too big to import.")
            raw = archive.read(info)
            text = raw.decode("utf-8", errors="replace")
            if kind == "analytics":
                parts = rel.split("/")
                # analytics/<account>/<channel>.json, or older analytics/<channel>.json
                account = parts[1] if len(parts) == 3 else ""
                channel = posixpath.splitext(parts[-1])[0].lower()
                try:
                    data = json.loads(text)
                except ValueError:
                    continue
                if isinstance(data, dict):
                    found["analytics"][(account.lower(), channel)] = data
            else:
                found["run_py"] = text
    if not found["analytics"] and not found["logs"] and not found["run_py"]:
        raise ImportError_("No analytics, logs or run.py found in the zip. Zip the whole miner folder.")
    return found


def parse_analytics(data):
    """(series, events): series = [[ms, points, reason]], events = [[ms, kind, text]], both sorted."""
    series, events = [], []
    for point in data.get("series") or []:
        if not isinstance(point, dict):
            continue
        try:
            x, y = int(point["x"]), int(point["y"])
        except (KeyError, TypeError, ValueError):
            continue
        series.append([x, y, str(point.get("z") or "Watch")])
    for note in data.get("annotations") or []:
        if not isinstance(note, dict):
            continue
        try:
            x = int(note["x"])
        except (KeyError, TypeError, ValueError):
            continue
        label = note.get("label") if isinstance(note.get("label"), dict) else {}
        color = str(note.get("borderColor") or "").lower()
        events.append([x, ANNOTATION_KINDS.get(color, "event"), str(label.get("text") or "")])
    series.sort(key=lambda p: p[0])
    events.sort(key=lambda e: e[0])
    return series, events


def _log_time(line, year_hint=None):
    match = LOG_TIME.match(line)
    if not match:
        return None
    day, clock = match.groups()
    try:
        if day.count("/") == 2:
            stamp = datetime.strptime(f"{day} {clock}", "%d/%m/%y %H:%M:%S")
        else:  # the "less" log format has no year
            stamp = datetime.strptime(f"{day}/{year_hint or datetime.now().year} {clock}", "%d/%m/%Y %H:%M:%S")
    except ValueError:
        return None
    return stamp.astimezone(timezone.utc)  # the miner logs local time


def _iso_utc(text):
    try:
        value = datetime.fromisoformat(text.strip())
    except ValueError:
        return ""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


def parse_logs(account, texts):
    """Gift subs and claimed drops found in the old miner's log files."""
    subs, drops = {}, {}
    for text in texts:
        for line in text.splitlines():
            if "Gift Sub from" in line:
                match = GIFT_SUB.search(line)
                if not match:
                    continue
                when = _log_time(line)
                channel = (match.group("channel") or "").strip()
                ends = _iso_utc(match.group("ends"))
                who = (match.group("account") or account).lower()
                key = f"twitch|{who}|{channel.lower()}|{ends[:16]}"
                received = when.isoformat() if when else ""
                old = subs.get(key)
                if old and old["received_at"] and (not received or old["received_at"] <= received):
                    continue  # the miner logs a gift sub again on every start: keep the first time
                gifter = match.group("gifter").strip()
                subs[key] = {
                    "key": key, "platform": "twitch", "kind": "gift", "account": who,
                    "channel": channel, "tier": f"Tier {match.group('tier')}" if match.group("tier") else "",
                    "gifter": "" if gifter == "Anonymous" else gifter,
                    "received_at": received, "ends_at": ends, "source": "import",
                }
            elif "Claim " in line:
                fields = None
                match = DROP_CLAIM.search(line)
                if match:
                    fields = dict(DROP_FIELDS.findall(match.group("body")))
                else:
                    less = DROP_CLAIM_LESS.search(line)
                    if less and "[claim_drop]" in line:
                        fields = {"name": less.group("name"), "benefit": less.group("benefit")}
                if not fields or not fields.get("name"):
                    continue
                when = _log_time(line)
                drop_id = fields.get("id") or fields["name"]
                key = f"twitch|{account}|{drop_id}"
                if key in drops:
                    continue
                drops[key] = {
                    "key": key, "platform": "twitch", "account_id": f"twitch:{account}", "account": account,
                    "reward": fields.get("benefit") or fields["name"], "image": "",
                    "campaign_id": "", "campaign": fields["name"], "game": "", "game_image": "",
                    "claimed_at": when.isoformat() if when else "",
                    "campaign_starts_at": "", "campaign_ends_at": "", "by_miner": True, "imported": True,
                }
    return list(subs.values()), list(drops.values())


def _literal(node):
    """Plain values, and enum names like Strategy.SMART / ChatPresence.ONLINE as their name."""
    try:
        return ast.literal_eval(node)
    except (ValueError, SyntaxError, TypeError):
        pass
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Name):
        return node.id
    return None


def _call_name(node):
    func = node.func
    return func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")


def parse_run_py(text):
    """Settings of the old miner: the account name, streamer settings and the bet strategy."""
    result = {"username": "", "streamer": {}, "bet": {}, "priority": [], "streamers": []}
    if not text:
        return result
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return result
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = _call_name(node)
        if name == "TwitchChannelPointsMiner":
            for kw in node.keywords:
                if kw.arg == "username":
                    result["username"] = str(_literal(kw.value) or "").lower()
                elif kw.arg == "priority" and isinstance(kw.value, (ast.List, ast.Tuple)):
                    result["priority"] = [str(_literal(e)) for e in kw.value.elts if _literal(e)]
        elif name == "StreamerSettings" and not result["streamer"]:
            for kw in node.keywords:
                if kw.arg in SETTING_KEYS:
                    result["streamer"][kw.arg] = _literal(kw.value)
        elif name == "BetSettings" and not result["bet"]:
            for kw in node.keywords:
                if kw.arg in BET_KEYS and kw.arg != "filter_condition":
                    result["bet"][kw.arg] = _literal(kw.value)
        elif name == "Streamer" and node.args:
            channel = _literal(node.args[0])
            if isinstance(channel, str):
                result["streamers"].append(channel.lower())
        elif name in ("mine", "run"):
            for arg in node.args:
                if isinstance(arg, (ast.List, ast.Tuple)):
                    for element in arg.elts:
                        value = _literal(element)
                        if isinstance(value, str):
                            result["streamers"].append(value.lower())
            for kw in node.keywords:
                if kw.arg == "followers":
                    result["followers"] = bool(_literal(kw.value))
    return result
