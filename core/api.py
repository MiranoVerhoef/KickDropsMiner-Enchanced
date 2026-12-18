"""Talking to Kick: channels, drop campaigns and progress, claims, reward cases and the profile.

Everything goes straight to Kick's web API first (plain HTTPS with the account's saved login).
Only when Kick refuses that (Cloudflare) does a hidden, throwaway Chrome make the same call from
inside a kick.com page, and it is closed again before the function returns.
"""
import contextlib
import copy
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from utils.helpers import _kick_username_from_url, cookie_file_for_account, cookie_file_for_domain, debug_print

from .browser import CookieManager, accept_kick_cookies, make_chrome_driver
from .hidden_window import hide_window

KICK_API = "https://web.kick.com/api/v1"
DROPS_CAMPAIGNS_URL = f"{KICK_API}/drops/campaigns"
DROPS_PROGRESS_URL = f"{KICK_API}/drops/progress"
DROPS_CLAIM_URL = f"{KICK_API}/drops/claim"
GAMIFICATION_CHALLENGES_URL = f"{KICK_API}/gamification/challenges"
KICK_USER_URL = "https://kick.com/api/v1/user"
CHANNEL_URL = "https://kick.com/api/v2/channels/{}"

# Sent with every request, as a normal browser would.
_LIVE_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://kick.com/",
}


# ---- plain HTTP ---------------------------------------------------------------------------------


def _get_json(url, timeout=8):
    """GET without a login. The parsed JSON, or None on any failure."""
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=_LIVE_HEADERS), timeout=timeout) as answer:
            return json.loads(answer.read().decode("utf-8", "replace"))
    except Exception as error:
        debug_print(f"DEBUG: GET {url} failed: {error}")
        return None


def _saved_cookies(account_id=None):
    """The account's saved kick.com cookies (from the old shared file when it has none of its own)."""
    path = cookie_file_for_account("kick.com", account_id)
    for candidate in (path, cookie_file_for_domain("kick.com")):
        try:
            with open(candidate, "r", encoding="utf-8") as file:
                cookies = json.load(file)
        except (OSError, ValueError):
            continue
        return cookies if isinstance(cookies, list) else []
    return []


def _account_session(account_id=None):
    """(session token, Cookie header) from the account's saved login; ("", "") when signed out."""
    now = time.time()
    alive = [c for c in _saved_cookies(account_id)
             if isinstance(c, dict) and c.get("name") and (not c.get("expiry") or c["expiry"] > now)]
    token = next((c.get("value") or "" for c in alive if c["name"] == "session_token"), "")
    header = "; ".join(f"{c['name']}={c.get('value', '')}" for c in alive
                       if "kick.com" in str(c.get("domain") or "kick.com"))
    return urllib.parse.unquote(token), header


def kick_api_request(url, method="GET", account_id=None, auth=False, body=None, timeout=15, token=None):
    """Call Kick's web API. Returns (HTTP status, parsed JSON or None).

    auth: sign the request with the account's saved login (401 without sending anything when
    there is none). token: sign it with this session token instead. Status 0: no answer.
    """
    headers = {**_LIVE_HEADERS, "Accept": "application/json", "Origin": "https://kick.com"}
    if not token and auth:
        token, cookie_header = _account_session(account_id)
        if not token:
            return 401, None
        if cookie_header:
            headers["Cookie"] = cookie_header
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    elif method != "GET":
        data = b""
    try:
        request = urllib.request.Request(url, data=data, headers=headers, method=method)
        with urllib.request.urlopen(request, timeout=timeout) as answer:
            status, raw = answer.status, answer.read()
    except urllib.error.HTTPError as error:
        status, raw = error.code, (error.read() if error.fp else b"")
    except Exception as error:
        debug_print(f"DEBUG: {method} {url} got no answer: {error}")
        return 0, None
    try:
        return status, (json.loads(raw.decode("utf-8")) if raw else None)
    except ValueError:
        return status, None  # not JSON, e.g. a Cloudflare page


def _data_list(status, payload):
    """The `data` list of a successful answer; None when the call did not work."""
    if status == 200 and isinstance(payload, dict) and isinstance(payload.get("data"), list):
        return payload["data"]
    return None


# ---- channels ----------------------------------------------------------------------------------------

# One answer per channel serves live status, category and "does it count" for 20 seconds, so
# the queue, every player and the counting check share one request. Failures are kept too,
# so a blocked API is not asked again at once.
CHANNEL_CACHE_SECONDS = 20
_channel_cache = {}  # lower-case name -> (monotonic time, channel dict or None)
_channel_cache_lock = threading.Lock()


def _channel(username, use_cache=True):
    key = username.lower()
    if use_cache:
        with _channel_cache_lock:
            kept = _channel_cache.get(key)
        if kept and time.monotonic() - kept[0] < CHANNEL_CACHE_SECONDS:
            return kept[1]
    found = _get_json(CHANNEL_URL.format(username), timeout=6)
    found = found if isinstance(found, dict) else None
    with _channel_cache_lock:
        _channel_cache[key] = (time.monotonic(), found)
    return found


def kick_channel_info(url):
    """Kick's record of a channel (id, livestream, ...), or None."""
    username = _kick_username_from_url(url)
    return _channel(username) if username else None


def kick_live_status_by_api(url, use_cache=True):
    """True or False when Kick says whether the channel is live; None when unknown."""
    username = _kick_username_from_url(url)
    if not username:
        return None
    channel = _channel(username, use_cache)
    if channel is None:
        return None
    stream = channel.get("livestream")
    return bool(stream and stream.get("is_live"))


def _live_category(channel):
    stream = channel.get("livestream") if isinstance(channel, dict) else None
    if not stream or not stream.get("is_live"):
        return None
    categories = stream.get("categories") or []
    return categories[0].get("id") if categories and isinstance(categories[0], dict) else None


def kick_channel_category_id(url):
    """The category id of the channel's live stream; None when offline or unknown."""
    return _live_category(kick_channel_info(url))


def stream_counts_for_campaign(url, campaign_id, account_id=None):
    """Does watching this stream now earn progress for the campaign, according to Kick?

    None when that cannot be told (offline, no answer), so a player keeps watching rather than
    switching on a guess.
    """
    if not campaign_id:
        return None
    channel = kick_channel_info(url)
    category = _live_category(channel)
    if not channel or not channel.get("id") or category is None:
        return None
    ask = f"{KICK_API}/drops/campaigns/livestream?" + urllib.parse.urlencode(
        {"channel_id": channel["id"], "category_id": category})
    status, payload = kick_api_request(ask, account_id=account_id, auth=True)
    if status == 401:  # no saved login: Kick answers this one without
        status, payload = kick_api_request(ask)
    running = _data_list(status, payload)
    if running is None:
        return None
    return any(isinstance(c, dict) and str(c.get("id")) == str(campaign_id) for c in running)


def _live_streams(**query):
    """Kick's live streams, most viewers first: [(slug, viewers)] with family-friendly ones first."""
    payload = _get_json(f"{KICK_API}/livestreams?" + urllib.parse.urlencode(
        {"limit": int(query.pop("limit")), "sort": "viewer_count_desc", **query}))
    streams = payload.get("data") if isinstance(payload, dict) else None
    if isinstance(streams, dict):
        streams = streams.get("livestreams") or []
    family, mature = [], []
    for stream in streams if isinstance(streams, list) else []:
        if not isinstance(stream, dict):
            continue
        slug = (stream.get("channel") or {}).get("slug") or stream.get("slug")
        if slug:
            (mature if stream.get("is_mature") else family).append((slug, stream.get("viewer_count") or 0))
    return family + mature


def fetch_category_live_channels(category_id, limit=12):
    """Live channels of a game: [{url, username, viewers}]."""
    if not category_id:
        return []
    return [{"url": f"https://kick.com/{slug}", "username": slug, "viewers": viewers}
            for slug, viewers in _live_streams(limit=limit, category_id=category_id)]


def fetch_top_live_channels(limit=12):
    """URLs of Kick's most-watched live channels."""
    return [f"https://kick.com/{slug}" for slug, _ in _live_streams(limit=limit)]


def resolve_category_id(slug):
    """The category id for a slug such as counter-strike-2; None when unknown."""
    if not slug:
        return None
    found = _get_json(f"https://kick.com/api/v1/subcategories/{urllib.parse.quote(str(slug), safe='')}")
    return found.get("id") if isinstance(found, dict) else None


def normalize_channel_url(value):
    """'name', '@name', 'kick.com/name' or a full link -> 'https://kick.com/name' ('' for nothing)."""
    value = (value or "").strip()
    if not value:
        return ""
    if "://" not in value:
        value = f"https://{value}" if "kick.com" in value else f"https://kick.com/{value.lstrip('@/')}"
    slug = _kick_username_from_url(value)
    return f"https://kick.com/{slug}" if slug else ""


# ---- the Chrome fallback ---------------------------------------------------------------------------

# fetch() from inside a kick.com page, so the browser's Cloudflare pass and cookies apply.
_PAGE_FETCH_SCRIPT = """
const [url, method, token] = arguments;
const headers = {Accept: 'application/json'};
if (token) headers.Authorization = 'Bearer ' + token;
return fetch(url, {method, headers, credentials: 'include'})
  .then((r) => r.text().then((body) => ({status: r.status, body})))
  .catch(() => ({status: 0, body: ''}));
"""


def _browser_token(driver):
    try:
        cookie = next((c for c in driver.get_cookies() if c.get("name") == "session_token"), None)
    except Exception:
        return ""
    return urllib.parse.unquote(cookie.get("value") or "") if cookie else ""


def _page_request(driver, url, method="GET", token=None):
    """(status, JSON or None) for a call made by the page; the page's own login when token is None."""
    if token is None:
        token = _browser_token(driver)
    try:
        answer = driver.execute_script(_PAGE_FETCH_SCRIPT, url, method, token or "")
    except Exception as error:
        debug_print(f"DEBUG: page fetch of {url} failed: {error}")
        return 0, None
    answer = answer if isinstance(answer, dict) else {}
    try:
        return int(answer.get("status") or 0), (json.loads(answer["body"]) if answer.get("body") else None)
    except ValueError:
        return int(answer.get("status") or 0), None


@contextlib.contextmanager
def _kick_page(account_id=None, driver=None, headless=False, width=400, height=300):
    """A kick.com page signed in as the account.

    The given driver is used as it is (and left open); otherwise a hidden throwaway Chrome is
    started and closed again afterwards.
    """
    if driver is not None:
        yield driver
        return
    own = make_chrome_driver(headless=headless, visible_width=width, visible_height=height, temporary_profile=True)
    try:
        if not headless:
            try:
                hide_window(own, 400, 300)
            except Exception:
                pass
        own.get("https://kick.com")
        if CookieManager.load_cookies(own, "kick.com", account_id):
            own.refresh()
            time.sleep(1)  # let Kick settle the session before calling its API
        yield own
    finally:
        try:
            own.quit()
        except Exception:
            pass


# ---- drop campaigns and progress ------------------------------------------------------------------------


# Copied from Kick's campaign (key, value when missing), in the order the app shows them.
_CAMPAIGN_FIELDS = (("id", None), ("name", "Unknown Campaign"), ("status", "unknown"),
                    ("starts_at", None), ("ends_at", None), ("rewards", []))
# Taken from the campaign's category: (app key, Kick's key, value when missing).
_GAME_FIELDS = (("game", "name", "Unknown Game"), ("game_slug", "slug", ""), ("game_image", "image_url", ""))


def _campaigns_from_response(payload):
    """Kick's campaign list as the app uses it.

    Campaigns of one channel list are kept; game-wide ones (no channels) only while active or upcoming.
    """
    found = []
    for campaign in (payload.get("data") if isinstance(payload, dict) else None) or []:
        if not isinstance(campaign, dict):
            continue
        category = campaign.get("category") or {}
        channels = [{"slug": c["slug"],
                     "username": (c.get("user") or {}).get("username") or c["slug"],
                     "url": f"https://kick.com/{c['slug']}",
                     "profile_picture": (c.get("user") or {}).get("profile_picture", "")}
                    for c in campaign.get("channels") or [] if isinstance(c, dict) and c.get("slug")]
        if not channels and str(campaign.get("status") or "").lower() not in ("active", "upcoming"):
            continue
        entry = {key: campaign[key] if key in campaign else copy.copy(fallback) for key, fallback in _CAMPAIGN_FIELDS}
        game = {key: category.get(source, fallback) for key, source, fallback in _GAME_FIELDS}
        entry.update(game, channels=channels,
                     category={"id": category.get("id"), "name": category.get("name", ""), "slug": game["game_slug"]})
        found.append(entry)
    return found


def fetch_drop_campaigns():
    """{"campaigns": [...], "driver": None}: Kick's drop campaigns."""
    status, payload = kick_api_request(DROPS_CAMPAIGNS_URL)
    if _data_list(status, payload) is None:
        print(f"Kick's API answered {status} for the drop list; asking through Chrome", flush=True)
        try:
            with _kick_page() as page:
                status, payload = _page_request(page, DROPS_CAMPAIGNS_URL, token="")
        except Exception as error:
            print(f"Error fetching drop campaigns: {error}", flush=True)
            return {"campaigns": [], "driver": None}
        if _data_list(status, payload) is None:
            print(f"Kick refused the drop list ({status})", flush=True)
            return {"campaigns": [], "driver": None}
    campaigns = _campaigns_from_response(payload)
    print(f"Fetched {len(campaigns)} campaigns", flush=True)
    return {"campaigns": campaigns, "driver": None}


def fetch_drops_progress(driver=None, account_id=None, headless=False):
    """{"progress": [...], "driver": None}: the account's progress on every campaign.

    driver: a player's Chrome to ask through when the API refuses (it stays open).
    """
    status, payload = kick_api_request(DROPS_PROGRESS_URL, account_id=account_id, auth=True)
    progress = _data_list(status, payload)
    if progress is not None:
        debug_print(f"DEBUG: progress of {len(progress)} campaign(s) from Kick's API")
        return {"progress": progress, "driver": None}
    if status == 401 and driver is None:
        print("Drop progress: this account has no saved Kick login", flush=True)
        return {"progress": [], "driver": None}
    print(f"Kick's API answered {status} for drop progress; asking through Chrome", flush=True)
    try:
        with _kick_page(account_id, driver, headless) as page:
            progress = _data_list(*_page_request(page, DROPS_PROGRESS_URL))
    except Exception as error:
        print(f"Error fetching drops progress: {error}", flush=True)
        progress = None
    return {"progress": progress or [], "driver": None}


def fetch_drops_campaigns_and_progress(account_id=None):
    """{"campaigns", "progress", "driver": None} in one go (one Chrome when the API refuses)."""
    status, payload = kick_api_request(DROPS_CAMPAIGNS_URL)
    if _data_list(status, payload) is not None:
        campaigns = _campaigns_from_response(payload)
        progress = []
        if account_id or _saved_cookies(None):
            progress = fetch_drops_progress(account_id=account_id)["progress"]
        print(f"Fetched {len(campaigns)} campaigns and progress of {len(progress)}", flush=True)
        return {"campaigns": campaigns, "progress": progress, "driver": None}
    print(f"Kick's API answered {status} for the drop list; asking through Chrome", flush=True)
    try:
        with _kick_page(account_id) as page:
            status, payload = _page_request(page, DROPS_CAMPAIGNS_URL, token="")
            progress = _data_list(*_page_request(page, DROPS_PROGRESS_URL)) or []
    except Exception as error:
        print(f"Error fetching drops data: {error}", flush=True)
        return {"campaigns": [], "progress": [], "driver": None}
    if _data_list(status, payload) is None:
        print(f"Kick refused the drop list ({status})", flush=True)
        return {"campaigns": [], "progress": [], "driver": None}
    campaigns = _campaigns_from_response(payload)
    print(f"Fetched {len(campaigns)} campaigns and progress of {len(progress)} through Chrome", flush=True)
    return {"campaigns": campaigns, "progress": progress, "driver": None}


def claimable_rewards(progress):
    """The rewards of one campaign's progress that are earned but not claimed yet."""
    if not isinstance(progress, dict):
        return []
    units = progress.get("progress_units")
    has_units = isinstance(units, (int, float))
    ready = []
    for reward in progress.get("rewards") or []:
        if not isinstance(reward, dict) or reward.get("claimed"):
            continue
        share, needed = reward.get("progress"), reward.get("required_units")
        full = isinstance(share, (int, float)) and share >= 1
        enough = has_units and isinstance(needed, (int, float)) and 0 < needed <= units
        if full or enough:
            ready.append(reward)
    return ready


def _claim_through_api(account_id=None, got=None):
    """Claim earned drops with the call Kick's own page makes. (claimed, failed); claimed None when progress is unknown.

    got: a list that receives (campaign, reward) for every reward claimed.
    """
    status, payload = kick_api_request(DROPS_PROGRESS_URL, account_id=account_id, auth=True)
    progress = _data_list(status, payload)
    if progress is None:
        return None, 0
    claimed = failed = 0
    for campaign in progress:
        for reward in claimable_rewards(campaign):
            if not reward.get("id") or not campaign.get("id"):
                continue
            label = reward.get("name") or reward["id"]
            answer, _ = kick_api_request(DROPS_CLAIM_URL, "POST", account_id=account_id, auth=True,
                                         body={"reward_id": reward["id"], "campaign_id": campaign["id"]})
            if 200 <= answer < 300:
                claimed += 1
                if got is not None:
                    got.append((campaign, reward))
                print(f"Claimed '{label}' from {campaign.get('name') or 'a drop'}", flush=True)
            else:
                failed += 1
                print(f"Kick's API answered {answer} to claiming {label}", flush=True)
    return claimed, failed


# Clicks the first enabled "Claim" button (not "Claimed") on the inventory page.
_CLICK_CLAIM_SCRIPT = """
const label = (e) => (e.innerText || e.textContent || e.getAttribute('aria-label') || '').trim().toUpperCase();
const button = [...document.querySelectorAll("button, [role='button'], a")].find((e) => {
  const text = label(e);
  return text.includes('CLAIM') && !text.includes('CLAIMED') && !e.disabled && e.getClientRects().length > 0;
});
if (!button) return false;
button.scrollIntoView({block: 'center'});
button.click();
return true;
"""


def _click_claims_on_inventory(page):
    """Claim on kick.com/drops/inventory by clicking its buttons. Returns how many were clicked."""
    page.get("https://kick.com/drops/inventory")
    accept_kick_cookies(page)
    clicked, idle_rounds = 0, 0
    for _ in range(12):
        try:
            hit = bool(page.execute_script(_CLICK_CLAIM_SCRIPT))
        except Exception:
            hit = False
        if hit:
            clicked, idle_rounds = clicked + 1, 0
            time.sleep(2.5)  # Kick updates the list after a claim
            continue
        idle_rounds += 1
        if idle_rounds >= 3:
            break
        # Nothing (yet): the page may still be loading, or the button is further down.
        try:
            page.execute_script("window.scrollBy(0, Math.max(300, window.innerHeight * 0.8));")
        except Exception:
            pass
        accept_kick_cookies(page)
        time.sleep(1.5)
    return clicked


def claim_available_drops(driver=None, account_id=None, headless=False):
    """{"claimed": n, "rewards": [(campaign, reward)], "driver": None}: claim every earned drop.

    API first, then the inventory page; "rewards" only lists the ones claimed through the API.
    """
    claimed, got = 0, []
    if driver is None:
        done, failed = _claim_through_api(account_id, got)
        if done is not None and not failed:
            return {"claimed": done, "rewards": got, "driver": None}
        claimed = done or 0
    try:
        with _kick_page(account_id, driver, headless, 500, 500) as page:
            claimed += _click_claims_on_inventory(page)
    except Exception as error:
        print(f"Error claiming drops: {error}", flush=True)
    return {"claimed": claimed, "rewards": got, "driver": None}


# ---- the account -----------------------------------------------------------------------------------------


def fetch_kick_username(account_id=None, token=None):
    """The Kick user name of a saved account (or of a session token); None when Kick does not say."""
    if token:
        status, payload = kick_api_request(KICK_USER_URL, token=token, timeout=10)
    else:
        status, payload = kick_api_request(KICK_USER_URL, account_id=account_id, auth=True, timeout=10)
    if status != 200 or not isinstance(payload, dict):
        return None
    user = payload["data"] if isinstance(payload.get("data"), dict) else payload
    name = user.get("username")
    return name.strip() if isinstance(name, str) and name.strip() else None


def check_kick_login(account_id=None):
    """Does Kick still accept the account's saved login? True, False, or None when it cannot be told."""
    if not _account_session(account_id)[0]:
        return False
    status, payload = kick_api_request(DROPS_PROGRESS_URL, account_id=account_id, auth=True)
    if status == 200:
        return True
    # A dead login gets a JSON refusal; a Cloudflare block is an HTML page (no JSON).
    return False if status in (401, 403) and isinstance(payload, dict) else None


def _gamification(path, account_id):
    status, payload = kick_api_request(f"{KICK_API}/gamification/{path}", account_id=account_id, auth=True)
    data = payload.get("data") if status == 200 and isinstance(payload, dict) else None
    return data if isinstance(data, dict) else {}


def fetch_kick_profile(account_id=None):
    """The account's watch streak and level ({streak, level, level_progress, level_badge}; None when unknown)."""
    profile = {"streak": None, "level": None, "level_progress": None, "level_badge": ""}
    streak = _gamification("streak", account_id).get("current_streak")
    if isinstance(streak, int):
        profile["streak"] = streak
    level = _gamification("user/level", account_id)
    if isinstance(level.get("level"), int):
        profile["level"] = level["level"]
        earned, missing = level.get("progress_xp"), level.get("xp_to_next_level")
        if isinstance(earned, (int, float)) and isinstance(missing, (int, float)) and earned + missing > 0:
            profile["level_progress"] = round(earned / (earned + missing), 3)
        badge = level.get("badge")
        profile["level_badge"] = (badge.get("image_url") if isinstance(badge, dict) else "") or ""
    return profile


# ---- reward cases (daily, weekly and event cases) --------------------------------------------------------


def parse_reward_challenges(payload):
    """The challenge list from Kick's answer (only entries with an id)."""
    found = payload.get("data") if isinstance(payload, dict) else payload
    if isinstance(found, dict):
        found = found.get("challenges") or found.get("data") or []
    return [c for c in found or [] if isinstance(c, dict) and c.get("id")]


def reward_challenge_title(challenge):
    for key in ("title", "name"):
        if isinstance(challenge.get(key), str) and challenge[key].strip():
            return challenge[key].strip()
    every = str(challenge.get("recurrence") or "").replace("_", " ").strip()
    return f"{every.title()} reward" if every else "Reward case"


def reward_challenge_remaining(challenge):
    """How much more watching (Kick counts minutes) the case needs; None when unknown."""
    condition = challenge.get("condition") or {}
    try:
        return max(0.0, float(condition.get("threshold") or 0) - float(condition.get("progress") or 0))
    except (TypeError, ValueError):
        return None


def _claim_cases(challenges, post):
    """Claim every claimable case with post(url) -> (status, JSON). Returns the result dict."""
    result = {"ok": True, "claimed": [], "rewards": [], "challenges": challenges, "error": ""}
    for case in challenges:
        if case.get("status") != "claimable":
            continue
        status, body = post(f"{GAMIFICATION_CHALLENGES_URL}/{urllib.parse.quote(str(case['id']), safe='')}/claim")
        if not 200 <= status < 300:
            debug_print(f"DEBUG: claiming reward case {case.get('id')} got {status}")
            continue
        case["status"] = "claimed"
        won = body.get("data") if isinstance(body, dict) else None
        if isinstance(won, dict):
            case["winner"], case["consolation"] = won.get("winner"), won.get("consolation")
        result["claimed"].append(reward_challenge_title(case))
        result["rewards"].append(reward_prize(case))
    # Cases claimed before (on kick.com, or before an update) still show what they gave.
    result["opened"] = [reward_prize(c) for c in challenges
                        if c.get("status") == "claimed" and (c.get("winner") or c.get("consolation"))]
    return result


def claim_reward_cases(account_id=None):
    """Claim every claimable reward case of the account.

    {"ok", "claimed": [titles], "rewards": [prizes], "opened": [prizes], "challenges", "error"}.
    """
    failed = {"ok": False, "claimed": [], "rewards": [], "challenges": [], "error": ""}
    status, payload = kick_api_request(GAMIFICATION_CHALLENGES_URL, account_id=account_id, auth=True)
    if status == 401 and not _account_session(account_id)[0]:
        return {**failed, "error": "not signed in"}
    if status == 200 and payload is not None:
        return _claim_cases(parse_reward_challenges(payload), lambda url: kick_api_request(
            url, "POST", account_id=account_id, auth=True))
    debug_print("DEBUG: Kick's API refused the reward cases; asking through Chrome")
    try:
        # Kick refuses headless Chrome here; a hidden window works.
        with _kick_page(account_id) as page:
            token = _browser_token(page)
            if not token:
                return {**failed, "error": "not signed in"}
            status, payload = _page_request(page, GAMIFICATION_CHALLENGES_URL, token=token)
            if status != 200:
                return {**failed, "error": f"challenges request returned {status}"}
            return _claim_cases(parse_reward_challenges(payload),
                                lambda url: _page_request(page, url, "POST", token))
    except Exception as error:
        return {**failed, "error": str(error)}


# ---- what a case gave ------------------------------------------------------------------------------------

RARITIES = ("common", "uncommon", "rare", "epic", "legendary", "mythic")
_ONLY_AN_ID = re.compile(r"^(?:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|[0-9a-f]{24,})$", re.I)


def _name_from_card(url):
    """('GOAT', 'legendary') from a card image like .../GOAT_Legendary_card_<hash>.png."""
    stem = urllib.parse.unquote(str(url or "").rsplit("/", 1)[-1].split("?", 1)[0]).rsplit(".", 1)[0]
    words = [w for w in stem.split("_") if w]
    for at, word in enumerate(words):
        if word.lower() in RARITIES:
            return " ".join(words[:at]).strip(), word.lower()
    return " ".join([w for w in words if w.lower() != "card"][:1]).strip(), ""


def _kind_from_image(url):
    url = str(url or "").lower()
    return "emote" if "/emotes/" in url else "badge" if "/badges/" in url else ""


def readable_prize(prize):
    """Kick sends some prizes with only an id as name; those get a label like "Uncommon emote"."""
    name = str(prize.get("item") or "")
    if prize.get("duplicate") or (name and not _ONLY_AN_ID.match(name)):
        return prize
    kind = prize.get("type") or _kind_from_image(prize.get("image")) or "item"
    return {**prize, "item": f"{str(prize.get('rarity') or '').title()} {kind}".strip(), "type": ""}


def _as_dict(value):
    return value if isinstance(value, dict) else {}


def reward_prize(case):
    """What a claimed case gave: item, rarity, type and image, or the watch time a duplicate gave."""
    won, spare, window = _as_dict(case.get("winner")), _as_dict(case.get("consolation")), _as_dict(case.get("window"))
    image = won.get("card_url") or won.get("thumbnail_url") or won.get("image_url") or ""
    card_name, card_rarity = _name_from_card(image)
    if _ONLY_AN_ID.match(card_name or ""):
        card_name = ""
    inner = next((won[k] for k in ("emote", "badge", "item") if isinstance(won.get(k), dict)), {})
    name = won.get("name") or won.get("title") or inner.get("name") or card_name
    kind = str(won.get("type") or inner.get("type") or "").lower() or _kind_from_image(
        f"{won.get('card_url') or ''} {won.get('thumbnail_url') or ''}")
    duplicate = bool(spare) and not won
    minutes = spare.get("watch_time_minutes") or _as_dict(won.get("watch_time")).get("watch_time_minutes") or 0
    if not name and minutes:
        name = f"+{int(minutes)} min watch time"
    return readable_prize({
        "challenge_id": str(case.get("id") or ""),
        "case": reward_challenge_title(case),
        "recurrence": case.get("recurrence") or "",
        "window_start": window.get("starts_at") or "",
        "item": name or ("Duplicate" if duplicate else ""),
        "rarity": "" if duplicate else str(won.get("rarity") or inner.get("rarity") or card_rarity or "").lower(),
        "type": kind,
        "image": image,
        "duplicate": duplicate or (bool(spare) and not image),
        "watch_minutes": int(minutes or 0),
    })
