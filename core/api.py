"""Kick API functions for fetching campaigns, progress, and streamer data"""
import json
import re
import os
import threading
import time
from core.hidden_window import hide_window
from concurrent.futures import ThreadPoolExecutor
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from selenium.webdriver.common.by import By

from utils.helpers import cookie_file_for_account, cookie_file_for_domain, debug_print, _kick_username_from_url
from .browser import make_chrome_driver, CookieManager, accept_kick_cookies


def kick_is_live_by_api(url: str) -> bool:
    """Returns True if the Kick channel is live (via API).
     In case of network error, returns True to avoid blocking the queue.
    """
    status = kick_live_status_by_api(url)
    return True if status is None else status


_LIVE_CACHE = {}
_LIVE_CACHE_LOCK = threading.Lock()
_LIVE_CACHE_SECONDS = 20
_LIVE_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://kick.com/",
}


def kick_live_status_by_api(url: str, use_cache=True):
    """Returns True/False when known, otherwise None (network error, blocked, not Kick, invalid URL).

    Results are cached for a few seconds so queue decisions do not hammer Kick.
    """
    username = _kick_username_from_url(url)
    if not username:
        return None
    key = username.lower()
    now = time.monotonic()
    if use_cache:
        with _LIVE_CACHE_LOCK:
            cached = _LIVE_CACHE.get(key)
        if cached and now - cached[0] < _LIVE_CACHE_SECONDS:
            return cached[1]
    status = None
    try:
        api_url = f"https://kick.com/api/v2/channels/{username}"
        req = urllib.request.Request(api_url, headers=_LIVE_HEADERS)
        with urllib.request.urlopen(req, timeout=6) as resp:
            data = json.load(resp)
        livestream = data.get("livestream") if isinstance(data, dict) else None
        status = bool(livestream and livestream.get("is_live"))
    except Exception:
        status = None
    with _LIVE_CACHE_LOCK:
        _LIVE_CACHE[key] = (now, status)
    return status


def kick_channel_info(url):
    """Kick's channel record (id, livestream, ...) through its API, or None."""
    username = _kick_username_from_url(url)
    if not username:
        return None
    try:
        request = urllib.request.Request(f"https://kick.com/api/v2/channels/{username}", headers=_LIVE_HEADERS)
        with urllib.request.urlopen(request, timeout=6) as response:
            data = json.load(response)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _live_category_id(channel):
    livestream = channel.get("livestream") if isinstance(channel, dict) else None
    if livestream and livestream.get("is_live"):
        categories = livestream.get("categories") or []
        if categories and isinstance(categories[0], dict):
            return categories[0].get("id")
    return None


def kick_channel_category_id(url):
    """Category id of a channel's current livestream through Kick's API; None when offline or unknown."""
    return _live_category_id(kick_channel_info(url))


def stream_counts_for_campaign(url, campaign_id, account_id=None):
    """Ask Kick whether watching this live stream now earns progress for the campaign.

    True or False when Kick says so; None when it cannot be told (offline, network,
    no login), so callers keep watching rather than switch on a guess.
    """
    if not campaign_id:
        return None
    channel = kick_channel_info(url)
    category_id = _live_category_id(channel)
    if not channel or not channel.get("id") or category_id is None:
        return None
    query = urllib.parse.urlencode({"channel_id": channel["id"], "category_id": category_id})
    status, payload = kick_api_request(f"{KICK_API}/drops/campaigns/livestream?{query}", account_id=account_id, auth=True)
    if status == 401:
        status, payload = kick_api_request(f"{KICK_API}/drops/campaigns/livestream?{query}")
    campaigns = _api_data_list(status, payload)
    if campaigns is None:
        return None
    return any(isinstance(c, dict) and str(c.get("id")) == str(campaign_id) for c in campaigns)


def kick_live_statuses(urls, max_workers=8):
    """Check many channels at once. Returns {url: True | False | None} in input order."""
    unique = [u for i, u in enumerate(urls) if u and u not in urls[:i]]
    if not unique:
        return {}
    with ThreadPoolExecutor(max_workers=min(max_workers, len(unique))) as pool:
        results = list(pool.map(kick_live_status_by_api, unique))
    return dict(zip(unique, results))


def is_campaign_expired(campaign):
    """Check if a campaign has expired based on ends_at timestamp"""
    try:
        ends_at = campaign.get("ends_at")
        if not ends_at:
            return False  # No end date means not expired
        
        now = datetime.now()
        
        if isinstance(ends_at, str):
            # Try ISO format first
            try:
                # Handle various ISO formats
                ends_at_clean = ends_at.replace("Z", "").replace("+00:00", "")
                # Try with microseconds
                try:
                    end_date = datetime.fromisoformat(ends_at_clean)
                except:
                    # Try without microseconds
                    if "." in ends_at_clean:
                        ends_at_clean = ends_at_clean.split(".")[0]
                    end_date = datetime.fromisoformat(ends_at_clean)
                
                # Compare (end_date is naive, now is naive, so direct comparison)
                return now >= end_date
            except:
                # Try parsing as Unix timestamp (string)
                try:
                    end_date = datetime.fromtimestamp(float(ends_at))
                    return now >= end_date
                except:
                    return False
        else:
            # Assume it's a numeric timestamp
            try:
                end_date = datetime.fromtimestamp(float(ends_at))
                return now >= end_date
            except:
                return False
    except Exception as e:
        print(f"Error checking expiration: {e}")
        return False  # On error, assume not expired


def fetch_live_streamers_by_category(category_id, limit=24, driver=None):
    """Fetches live streamers currently streaming a specific game category.
    Uses category_id from the campaign data.
    Returns list of channel URLs.
    """
    if not category_id:
        return []
    
    should_close_driver = False
    if driver is None:
        try:
            driver = make_chrome_driver(headless=False, visible_width=400, visible_height=300, temporary_profile=True)
            try:
                hide_window(driver, 400, 300)
            except:
                pass
            driver.get("https://kick.com")
            time.sleep(1)
            
            # Load cookies
            cookie_path = cookie_file_for_domain("kick.com")
            if os.path.exists(cookie_path):
                with open(cookie_path, "r", encoding="utf-8") as f:
                    cookies = json.load(f)
                for cookie in cookies:
                    try:
                        if "expiry" in cookie and cookie["expiry"] is None:
                            del cookie["expiry"]
                        driver.add_cookie(cookie)
                    except:
                        pass
                driver.refresh()
                time.sleep(1)
            should_close_driver = True
        except Exception as e:
            print(f"Error creating driver for game search: {e}")
            return []
    
    try:
        # Use the correct API endpoint with category_id
        api_url = f"https://web.kick.com/api/v1/livestreams?limit={limit}&sort=viewer_count_desc&category_id={category_id}"
        debug_print(f"DEBUG: Fetching from API: {api_url}")
        
        fetch_script = f"""
        return fetch('{api_url}', {{
            method: 'GET',
            headers: {{
                'Accept': 'application/json',
            }},
            credentials: 'include'
        }})
        .then(response => {{
            console.log('Response status:', response.status);
            return response.text();
        }})
        .then(data => data)
        .catch(error => JSON.stringify({{error: error.toString()}}));
        """
        
        debug_print("DEBUG: Executing fetch script in browser...")
        page_text = driver.execute_script(fetch_script)
        debug_print(f"DEBUG: Received response (first 500 chars): {page_text[:500]}")
        
        if not page_text or "error" in page_text.lower():
            debug_print(f"DEBUG: Error in response: {page_text[:500]}")
            return []
        
        debug_print("DEBUG: Parsing JSON response...")
        data = json.loads(page_text)
        debug_print(f"DEBUG: Parsed data keys: {list(data.keys())}")
        
        streamers = []
        # Handle response format - nested structure: {"data": {"livestreams": [...]}}
        data_obj = data.get("data", {})
        if isinstance(data_obj, dict):
            # Nested structure: data.livestreams
            streams = data_obj.get("livestreams", [])
            debug_print(f"DEBUG: Found {len(streams)} streams in nested structure")
        elif isinstance(data_obj, list):
            # Flat structure: data is directly a list
            streams = data_obj
            debug_print(f"DEBUG: Found {len(streams)} streams in flat structure")
        else:
            streams = []
            debug_print(f"DEBUG: Unexpected data structure: {type(data_obj)}")
        
        debug_print(f"DEBUG: Processing {min(len(streams), limit)} streams (limit={limit})")
        
        for idx, stream in enumerate(streams[:limit]):
            try:
                debug_print(f"DEBUG: Processing stream {idx + 1}/{min(len(streams), limit)}")
                # Extract channel slug/username
                channel = stream.get("channel", {})
                if not channel:
                    debug_print(f"DEBUG: Stream {idx + 1} has no channel data")
                    continue
                
                debug_print(f"DEBUG: Channel data keys: {list(channel.keys())}")
                slug = channel.get("slug")
                if not slug:
                    # Try alternative structure
                    user = channel.get("user", {})
                    slug = user.get("username") or user.get("slug")
                    debug_print(f"DEBUG: Got slug from user object: {slug}")
                
                if slug:
                    viewer_count = stream.get("viewer_count", 0)
                    title = stream.get("session_title", "")
                    debug_print(f"DEBUG: Adding streamer: {slug} ({viewer_count} viewers) - {title[:50]}")
                    streamers.append({
                        "url": f"https://kick.com/{slug}",
                        "username": slug,
                        "title": title,
                        "viewer_count": viewer_count
                    })
                else:
                    debug_print(f"DEBUG: Could not extract slug from stream {idx + 1}")
            except Exception as e:
                debug_print(f"DEBUG: Error parsing stream {idx + 1}: {e}")
                import traceback
                traceback.print_exc()
                continue
        
        debug_print(f"DEBUG: Successfully parsed {len(streamers)} streamers")
        return streamers
    except Exception as e:
        print(f"Error fetching streamers for category_id {category_id}: {e}")
        import traceback
        traceback.print_exc()
        return []
    finally:
        if should_close_driver and driver:
            try:
                driver.quit()
            except:
                pass


def _load_cookies_to_driver(driver, account_id=None):
    """Helper to load cookies into driver"""
    cookie_path = cookie_file_for_account("kick.com", account_id)
    if not os.path.exists(cookie_path):
        cookie_path = cookie_file_for_domain("kick.com")
    if os.path.exists(cookie_path):
        with open(cookie_path, "r", encoding="utf-8") as f:
            cookies = json.load(f)
        for cookie in cookies:
            try:
                if "expiry" in cookie and cookie["expiry"] is None:
                    del cookie["expiry"]
                driver.add_cookie(cookie)
            except:
                pass
        driver.refresh()
        time.sleep(1)


KICK_API = "https://web.kick.com/api/v1"
DROPS_CAMPAIGNS_URL = f"{KICK_API}/drops/campaigns"
DROPS_PROGRESS_URL = f"{KICK_API}/drops/progress"


def _account_cookies(account_id=None):
    """The saved Kick cookies of an account (list of dicts), or []."""
    path = cookie_file_for_account("kick.com", account_id)
    if not os.path.exists(path):
        path = cookie_file_for_domain("kick.com")
    try:
        with open(path, "r", encoding="utf-8") as f:
            cookies = json.load(f)
        return cookies if isinstance(cookies, list) else []
    except Exception:
        return []


def _account_session(account_id=None):
    """(session token, Cookie header) from an account's saved Kick login."""
    cookies = [c for c in _account_cookies(account_id) if isinstance(c, dict) and c.get("name")]
    now = time.time()
    cookies = [c for c in cookies if not c.get("expiry") or c["expiry"] > now]
    token = next((c.get("value") or "" for c in cookies if c["name"] == "session_token"), "")
    jar = "; ".join(f"{c['name']}={c.get('value', '')}" for c in cookies if "kick.com" in str(c.get("domain") or "kick.com"))
    return urllib.parse.unquote(token), jar


def kick_api_request(url, method="GET", account_id=None, auth=False, body=None, timeout=15, token=None):
    """Call Kick's web API directly, without Chrome.

    Returns (status, parsed JSON or None). Status 0 means a network error,
    401 without a request means the account has no saved login.
    """
    headers = {**_LIVE_HEADERS, "Accept": "application/json", "Origin": "https://kick.com"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    elif auth:
        token, jar = _account_session(account_id)
        if not token:
            return 401, None
        headers["Authorization"] = f"Bearer {token}"
        if jar:
            headers["Cookie"] = jar
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    elif method != "GET":
        data = b""
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status, raw = response.status, response.read()
    except urllib.error.HTTPError as exc:
        status, raw = exc.code, exc.read() if exc.fp else b""
    except Exception as exc:
        debug_print(f"DEBUG: Kick API {method} {url} failed: {exc}")
        return 0, None
    try:
        return status, json.loads(raw.decode("utf-8")) if raw else None
    except ValueError:
        return status, None  # e.g. a Cloudflare page instead of JSON


KICK_USER_URL = "https://kick.com/api/v1/user"


def fetch_kick_username(account_id=None, token=None):
    """The Kick user name of a saved account, or of a session token; None when Kick does not say."""
    if token:
        status, payload = kick_api_request(KICK_USER_URL, token=token, timeout=10)
    else:
        status, payload = kick_api_request(KICK_USER_URL, account_id=account_id, auth=True, timeout=10)
    if status != 200 or not isinstance(payload, dict):
        return None
    user = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    name = user.get("username")
    return name.strip() if isinstance(name, str) and name.strip() else None


def _api_data_list(status, payload):
    """The 'data' list of a successful API answer, or None when the call did not work."""
    if status != 200 or not isinstance(payload, dict):
        return None
    data = payload.get("data")
    return data if isinstance(data, list) else None


def _campaigns_from_response(response):
    """Turn Kick's drops/campaigns answer into the app's campaign dicts."""
    campaigns = []
    data = response.get("data", []) if isinstance(response, dict) else []
    if not isinstance(data, list):
        return campaigns
    for campaign in data:
        if not isinstance(campaign, dict):
            continue
        category = campaign.get("category") or {}
        campaign_info = {
            "id": campaign.get("id"),
            "name": campaign.get("name", "Unknown Campaign"),
            "game": category.get("name", "Unknown Game"),
            "game_slug": category.get("slug", ""),
            "game_image": category.get("image_url", ""),
            "category": {
                "id": category.get("id"),
                "name": category.get("name", ""),
                "slug": category.get("slug", ""),
            },
            "status": campaign.get("status", "unknown"),
            "starts_at": campaign.get("starts_at"),
            "ends_at": campaign.get("ends_at"),
            "rewards": campaign.get("rewards", []),
            "channels": [],
        }
        for channel in campaign.get("channels") or []:
            if isinstance(channel, dict) and channel.get("slug"):
                slug = channel["slug"]
                user = channel.get("user") or {}
                campaign_info["channels"].append({
                    "slug": slug,
                    "username": user.get("username") or slug,
                    "url": f"https://kick.com/{slug}",
                    "profile_picture": user.get("profile_picture", ""),
                })
        # Category-wide drops have no channels; keep the ones that run or are coming.
        if campaign_info["channels"] or str(campaign.get("status") or "").lower() in ("active", "upcoming"):
            campaigns.append(campaign_info)
    return campaigns


def fetch_drop_campaigns():
    """Fetches active drop campaigns from the Kick API.
     Uses undetected_chromedriver to bypass Cloudflare and handle compression.
    """
    status, payload = kick_api_request(DROPS_CAMPAIGNS_URL)
    if _api_data_list(status, payload) is not None:
        campaigns = _campaigns_from_response(payload)
        print(f"Fetched {len(campaigns)} campaigns from Kick's API")
        return {"campaigns": campaigns, "driver": None}
    print(f"Kick's API answered {status}; loading drops through Chrome instead")
    driver = None
    try:
        api_url = DROPS_CAMPAIGNS_URL

        print(f"Fetching drops...")

        # ONLY for fetching campaigns: uses a small off-screen window
        driver = make_chrome_driver(
            headless=False, visible_width=400, visible_height=300, temporary_profile=True
        )

        # Position the window off-screen to make it invisible
        try:
            hide_window(driver, 400, 300)
        except:
            pass
        
        # Visit kick.com and load cookies
        print("Establishing Session on kick.com...")
        driver.get("https://kick.com")
        time.sleep(1)
        _load_cookies_to_driver(driver)

        # Use JavaScript to make the fetch request from the page context
        print(f"Fetching Drops from API...")

        fetch_script = f"""
        return fetch('{api_url}', {{
            method: 'GET',
            headers: {{
                'Accept': 'application/json',
            }},
            credentials: 'include'
        }})
        .then(response => response.text())
        .then(data => data)
        .catch(error => JSON.stringify({{error: error.toString()}}));
        """

        # Execute the script and get the result
        page_text = driver.execute_script(fetch_script)

        # Check if blocked
        if "blocked by security policy" in page_text.lower():
            print(f"Request blocked! Response: {page_text}")
            if driver:
                try:
                    driver.quit()
                except:
                    pass
            return {"campaigns": [], "driver": None}

        # Parse le JSON
        response = json.loads(page_text)
        print(f"Successfully fetched campaign data!")
        print(f"We have found {len(response.get('data', []))} campaigns")

        campaigns = _campaigns_from_response(response)

        # Retourne les campagnes ET le driver
        return {"campaigns": campaigns, "driver": driver}
    except Exception as e:
        print(f"Error fetching drop campaigns: {e}")
        import traceback
        traceback.print_exc()
        # On error, close driver and return empty
        if driver:
            try:
                driver.quit()
            except:
                pass
        return {"campaigns": [], "driver": None}


def fetch_drops_progress(driver=None, account_id=None, headless=False):
    """Fetches current drop progress from the Kick API.
    Uses undetected_chromedriver and requires authentication via session_token cookie.
    If driver is provided, reuses it instead of creating a new one.
    """
    status, payload = kick_api_request(DROPS_PROGRESS_URL, account_id=account_id, auth=True)
    progress = _api_data_list(status, payload)
    if progress is not None:
        debug_print(f"DEBUG: Read progress of {len(progress)} campaign(s) from Kick's API")
        return {"progress": progress, "driver": None}
    if status == 401 and driver is None:
        print("Drop progress: no saved Kick login for this account")
        return {"progress": [], "driver": None}
    print(f"Kick's API answered {status}; reading progress through Chrome instead")

    use_existing_driver = driver is not None
    if not use_existing_driver:
        driver = None
    
    try:
        api_url = DROPS_PROGRESS_URL
        
        if not use_existing_driver:
            print("Fetching drops progress...")
            
            # Use the same approach as fetch_drop_campaigns
            driver = make_chrome_driver(
                headless=headless, visible_width=400, visible_height=300, temporary_profile=True
            )
            
            # Position window off-screen
            if not headless:
                try:
                    hide_window(driver, 400, 300)
                except:
                    pass
            
            # Visit kick.com and load cookies
            print("Establishing session on kick.com...")
            driver.get("https://kick.com")
            time.sleep(1)
            _load_cookies_to_driver(driver, account_id)
        else:
            print("Fetching progress from API (reusing existing session)...")
        
        # Get session_token cookie for Authorization header
        session_token = None
        try:
            all_cookies = driver.get_cookies()
            for cookie in all_cookies:
                if cookie.get("name") == "session_token":
                    session_token = cookie.get("value")
                    break
        except:
            pass
        
        if not session_token:
            print("Warning: No session_token cookie found. Progress may require authentication.")
        
        # Use JavaScript to make the fetch request with Authorization header
        print("Fetching progress from API...")
        
        # Build the fetch script with optional Authorization header
        auth_header = f"'Authorization': 'Bearer {session_token}'," if session_token else ""
        
        fetch_script = f"""
        return fetch('{api_url}', {{
            method: 'GET',
            headers: {{
                'Accept': 'application/json',
                {auth_header}
            }},
            credentials: 'include'
        }})
        .then(response => response.text())
        .then(data => data)
        .catch(error => JSON.stringify({{error: error.toString()}}));
        """
        
        # Execute the script and get the result
        page_text = driver.execute_script(fetch_script)
        
        # Check if blocked
        if "blocked by security policy" in page_text.lower():
            print(f"Request blocked! Response: {page_text}")
            if driver and not use_existing_driver:
                try:
                    driver.quit()
                except:
                    pass
            return {"progress": [], "driver": None}
        
        # Parse the JSON
        response = json.loads(page_text)
        print(f"Successfully fetched progress data!")
        print(f"Found {len(response.get('data', []))} campaigns with progress")
        
        # Return progress data
        progress_data = response.get("data", [])
        
        # Return driver only if we created it (not if it was passed in)
        return {"progress": progress_data, "driver": driver if not use_existing_driver else None}
        
    except Exception as e:
        print(f"Error fetching drops progress: {e}")
        import traceback
        traceback.print_exc()
        if driver and not use_existing_driver:
            try:
                driver.quit()
            except:
                pass
        return {"progress": [], "driver": None}


DROPS_CLAIM_URL = f"{KICK_API}/drops/claim"


def claimable_rewards(progress):
    """Rewards of one campaign's progress entry that are finished but not claimed."""
    if not isinstance(progress, dict):
        return []
    units = progress.get("progress_units")
    ready = []
    for reward in progress.get("rewards", []) or []:
        if not isinstance(reward, dict) or reward.get("claimed"):
            continue
        value = reward.get("progress")
        required = reward.get("required_units")
        if (isinstance(value, (int, float)) and value >= 1) or (
            isinstance(units, (int, float)) and isinstance(required, (int, float)) and 0 < required <= units
        ):
            ready.append(reward)
    return ready


def _claim_drops_direct(account_id=None):
    """Claim finished drop rewards through Kick's API, the call Kick's own page makes.

    Returns (claimed, failed); claimed is None when progress could not be read.
    """
    status, payload = kick_api_request(DROPS_PROGRESS_URL, account_id=account_id, auth=True)
    progress = _api_data_list(status, payload)
    if progress is None:
        return None, 0
    claimed = failed = 0
    for campaign in progress:
        for reward in claimable_rewards(campaign):
            if not reward.get("id") or not campaign.get("id"):
                continue
            claim_status, _ = kick_api_request(
                DROPS_CLAIM_URL, "POST", account_id=account_id, auth=True,
                body={"reward_id": reward["id"], "campaign_id": campaign["id"]},
            )
            if 200 <= claim_status < 300:
                claimed += 1
                print(f"Claimed '{reward.get('name') or reward['id']}' from {campaign.get('name') or 'a drop'}")
            else:
                failed += 1
                print(f"Kick's API answered {claim_status} to claiming {reward.get('name') or reward['id']}")
    return claimed, failed


def claim_available_drops(driver=None, account_id=None, headless=False):
    """Claim finished drop rewards: Kick's API first, the inventory page's buttons if that fails."""
    direct_claimed = 0
    if driver is None:
        done, failed = _claim_drops_direct(account_id)
        if done is not None and not failed:
            return {"claimed": done, "driver": None}
        direct_claimed = done or 0
    use_existing_driver = driver is not None
    clicked = 0
    if not use_existing_driver:
        driver = None

    try:
        if not use_existing_driver:
            driver = make_chrome_driver(headless=headless, visible_width=500, visible_height=500, temporary_profile=True)
            if not headless:
                try:
                    hide_window(driver, 400, 300)
                except Exception:
                    pass
            driver.get("https://kick.com")
            time.sleep(1)
            _load_cookies_to_driver(driver, account_id)
            driver.get("https://kick.com")
            time.sleep(1)
            accept_kick_cookies(driver)

        driver.get("https://kick.com/drops/inventory")
        time.sleep(5)
        accept_kick_cookies(driver)

        claim_xpaths = (
            "//button[contains(translate(normalize-space(.), "
            "'abcdefghijklmnopqrstuvwxyz', 'ABCDEFGHIJKLMNOPQRSTUVWXYZ'), 'CLAIM')]",
            "//*[@role='button' and contains(translate(normalize-space(.), "
            "'abcdefghijklmnopqrstuvwxyz', 'ABCDEFGHIJKLMNOPQRSTUVWXYZ'), 'CLAIM')]",
            "//a[contains(translate(normalize-space(.), "
            "'abcdefghijklmnopqrstuvwxyz', 'ABCDEFGHIJKLMNOPQRSTUVWXYZ'), 'CLAIM')]",
        )

        for attempt in range(12):
            if attempt:
                try:
                    driver.execute_script("window.scrollBy(0, Math.max(300, window.innerHeight * 0.8));")
                except Exception:
                    pass
                time.sleep(0.8)

            buttons = []
            for xpath in claim_xpaths:
                try:
                    buttons.extend(driver.find_elements(By.XPATH, xpath))
                except Exception:
                    pass
            if not buttons:
                try:
                    buttons = driver.execute_script(
                        """
                        return Array.from(document.querySelectorAll('button,[role="button"],a'))
                          .filter(e => /claim/i.test((e.innerText || e.textContent || e.getAttribute('aria-label') || '').trim()));
                        """
                    ) or []
                except Exception:
                    buttons = []

            clicked_this_round = False
            for button in buttons:
                try:
                    text = (button.text or "").strip().upper()
                    if not text:
                        text = str(driver.execute_script(
                            "return arguments[0].innerText || arguments[0].textContent || arguments[0].getAttribute('aria-label') || '';",
                            button,
                        ) or "").strip().upper()
                    if not text or "CLAIMED" in text or "CLAIM" not in text:
                        continue
                    if hasattr(button, "is_enabled") and not button.is_enabled():
                        continue
                    driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", button)
                    time.sleep(0.4)
                    try:
                        button.click()
                    except Exception:
                        driver.execute_script("arguments[0].click();", button)
                    clicked += 1
                    clicked_this_round = True
                    time.sleep(2.5)
                    break
                except Exception:
                    continue
            if not clicked_this_round:
                if attempt >= 2:
                    break
                time.sleep(1)

        return {"claimed": clicked + direct_claimed, "driver": driver if not use_existing_driver else None}
    except Exception as e:
        print(f"Error claiming drops: {e}")
        import traceback
        traceback.print_exc()
        if driver and not use_existing_driver:
            try:
                driver.quit()
            except Exception:
                pass
        return {"claimed": clicked + direct_claimed, "driver": None}


def fetch_drops_campaigns_and_progress(account_id=None):
    """Fetch campaigns and the account's progress: Kick's API first, one Chrome window if that fails."""
    status, payload = kick_api_request(DROPS_CAMPAIGNS_URL)
    if _api_data_list(status, payload) is not None:
        campaigns = _campaigns_from_response(payload)
        progress = []
        if account_id or _account_cookies(None):
            progress = fetch_drops_progress(account_id=account_id).get("progress", [])
        print(f"Fetched {len(campaigns)} campaigns and progress of {len(progress)} from Kick's API")
        return {"campaigns": campaigns, "progress": progress, "driver": None}
    print(f"Kick's API answered {status}; loading drops through Chrome instead")
    driver = None
    try:
        campaigns_api_url = "https://web.kick.com/api/v1/drops/campaigns"
        progress_api_url = "https://web.kick.com/api/v1/drops/progress"
        
        print("Fetching drops campaigns and progress...")
        
        # Create one driver for both requests
        driver = make_chrome_driver(
            headless=False, visible_width=400, visible_height=300, temporary_profile=True
        )
        
        # Position window off-screen
        try:
            hide_window(driver, 400, 300)
        except:
            pass
        
        # Visit kick.com and load cookies
        print("Establishing session on kick.com...")
        driver.get("https://kick.com")
        time.sleep(1)
        _load_cookies_to_driver(driver, account_id)
        
        # Get session_token cookie for Authorization header
        session_token = None
        try:
            all_cookies = driver.get_cookies()
            for cookie in all_cookies:
                if cookie.get("name") == "session_token":
                    session_token = cookie.get("value")
                    break
        except:
            pass
        
        # Fetch campaigns
        print("Fetching campaigns from API...")
        campaigns_script = f"""
        return fetch('{campaigns_api_url}', {{
            method: 'GET',
            headers: {{
                'Accept': 'application/json',
            }},
            credentials: 'include'
        }})
        .then(response => response.text())
        .then(data => data)
        .catch(error => JSON.stringify({{error: error.toString()}}));
        """
        
        campaigns_text = driver.execute_script(campaigns_script)
        
        # Fetch progress
        print("Fetching progress from API...")
        auth_header = f"'Authorization': 'Bearer {session_token}'," if session_token else ""
        progress_script = f"""
        return fetch('{progress_api_url}', {{
            method: 'GET',
            headers: {{
                'Accept': 'application/json',
                {auth_header}
            }},
            credentials: 'include'
        }})
        .then(response => response.text())
        .then(data => data)
        .catch(error => JSON.stringify({{error: error.toString()}}));
        """
        
        progress_text = driver.execute_script(progress_script)
        
        # Check if blocked
        if "blocked by security policy" in campaigns_text.lower():
            print(f"Campaigns request blocked! Response: {campaigns_text}")
            return {"campaigns": [], "progress": [], "driver": None}
        
        if "blocked by security policy" in progress_text.lower():
            print(f"Progress request blocked! Response: {progress_text}")
            # Still return campaigns even if progress is blocked
            progress_text = '{"data": []}'
        
        # Parse campaigns JSON
        campaigns = _campaigns_from_response(json.loads(campaigns_text))

        print(f"Successfully fetched {len(campaigns)} campaigns")
        
        # Parse progress JSON
        progress_response = json.loads(progress_text)
        progress_data = progress_response.get("data", [])
        print(f"Successfully fetched {len(progress_data)} campaigns with progress")
        
        return {"campaigns": campaigns, "progress": progress_data, "driver": driver}
        
    except Exception as e:
        print(f"Error fetching drops data: {e}")
        import traceback
        traceback.print_exc()
        if driver:
            try:
                driver.quit()
            except:
                pass
        return {"campaigns": [], "progress": [], "driver": None}



# --- Reward cases (Kick "gamification" challenges: daily, weekly and event cases) ---

GAMIFICATION_CHALLENGES_URL = "https://web.kick.com/api/v1/gamification/challenges"

_API_FETCH_SCRIPT = """
const url = arguments[0], method = arguments[1], token = arguments[2];
const headers = {'Accept': 'application/json'};
if (token) { headers['Authorization'] = 'Bearer ' + token; }
return fetch(url, {method: method, headers: headers, credentials: 'include'})
  .then(r => r.text().then(t => JSON.stringify({status: r.status, body: t})))
  .catch(e => JSON.stringify({status: 0, body: '', error: String(e)}));
"""


def _session_token(driver):
    try:
        for cookie in driver.get_cookies():
            if cookie.get("name") == "session_token":
                return urllib.parse.unquote(cookie.get("value") or "")
    except Exception:
        pass
    return ""


def _api_fetch(driver, url, method="GET", token=""):
    """Run fetch() inside the kick.com page so Cloudflare and cookies apply. Returns (status, json or None)."""
    raw = driver.execute_script(_API_FETCH_SCRIPT, url, method, token)
    result = json.loads(raw or "{}")
    status = int(result.get("status") or 0)
    body = result.get("body") or ""
    try:
        return status, json.loads(body) if body else None
    except ValueError:
        return status, None


def parse_reward_challenges(payload):
    """Normalise the challenges response into a list of dicts."""
    data = payload.get("data") if isinstance(payload, dict) else payload
    if isinstance(data, dict):
        data = data.get("challenges") or data.get("data") or []
    return [challenge for challenge in (data or []) if isinstance(challenge, dict) and challenge.get("id")]


def reward_challenge_title(challenge):
    for key in ("title", "name"):
        value = challenge.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    recurrence = str(challenge.get("recurrence") or "").replace("_", " ").strip()
    return f"{recurrence.title()} reward" if recurrence else "Reward case"


def reward_challenge_remaining(challenge):
    """Watch progress still needed before the case can be claimed (Kick counts minutes), or None."""
    condition = challenge.get("condition") or {}
    try:
        return max(0.0, float(condition.get("threshold") or 0) - float(condition.get("progress") or 0))
    except (TypeError, ValueError):
        return None


def check_kick_login(account_id=None):
    """Is the account's saved Kick login still accepted? True, False, or None when unknown."""
    if not _account_session(account_id)[0]:
        return False
    status, payload = kick_api_request(DROPS_PROGRESS_URL, account_id=account_id, auth=True)
    if status == 200:
        return True
    # Kick answers a dead login with JSON "Forbidden"; a Cloudflare block is an HTML page.
    if status in (401, 403) and isinstance(payload, dict):
        return False
    return None


def fetch_kick_profile(account_id=None):
    """The account's watch streak and level from Kick's API (keys are None when unknown)."""
    profile = {"streak": None, "level": None, "level_progress": None, "level_badge": ""}
    status, payload = kick_api_request(f"{KICK_API}/gamification/streak", account_id=account_id, auth=True)
    data = payload.get("data") if status == 200 and isinstance(payload, dict) else None
    if isinstance(data, dict) and isinstance(data.get("current_streak"), int):
        profile["streak"] = data["current_streak"]
    status, payload = kick_api_request(f"{KICK_API}/gamification/user/level", account_id=account_id, auth=True)
    data = payload.get("data") if status == 200 and isinstance(payload, dict) else None
    if isinstance(data, dict) and isinstance(data.get("level"), int):
        profile["level"] = data["level"]
        done, left = data.get("progress_xp"), data.get("xp_to_next_level")
        if isinstance(done, (int, float)) and isinstance(left, (int, float)) and done + left > 0:
            profile["level_progress"] = round(done / (done + left), 3)
        badge = data.get("badge") if isinstance(data.get("badge"), dict) else {}
        profile["level_badge"] = badge.get("image_url") or ""
    return profile


def _finish_reward_result(result, challenges):
    result["challenges"] = challenges
    # Cases claimed earlier (on kick.com or before an update) still carry their prize.
    result["opened"] = [
        reward_prize(challenge)
        for challenge in challenges
        if challenge.get("status") == "claimed" and (challenge.get("winner") or challenge.get("consolation"))
    ]
    result["ok"] = True
    return result


def _claim_challenge(challenge, status, body, result):
    if 200 <= status < 300:
        challenge["status"] = "claimed"
        data = body.get("data") if isinstance(body, dict) else None
        if isinstance(data, dict):
            challenge["winner"] = data.get("winner")
            challenge["consolation"] = data.get("consolation")
        result["claimed"].append(reward_challenge_title(challenge))
        result["rewards"].append(reward_prize(challenge))
    else:
        debug_print(f"DEBUG: Claiming reward case {challenge.get('id')} returned {status}")


def _claim_reward_cases_direct(account_id=None):
    """Reward cases through Kick's API. None when the API refuses, so Chrome can try."""
    result = {"ok": False, "claimed": [], "rewards": [], "challenges": [], "error": ""}
    status, payload = kick_api_request(GAMIFICATION_CHALLENGES_URL, account_id=account_id, auth=True)
    if status == 401 and not _account_session(account_id)[0]:
        result["error"] = "not signed in"
        return result
    if status != 200 or payload is None:
        return None
    challenges = parse_reward_challenges(payload)
    for challenge in challenges:
        if challenge.get("status") != "claimable":
            continue
        claim_url = f"{GAMIFICATION_CHALLENGES_URL}/{urllib.parse.quote(str(challenge['id']), safe='')}/claim"
        claim_status, claim_body = kick_api_request(claim_url, "POST", account_id=account_id, auth=True)
        _claim_challenge(challenge, claim_status, claim_body, result)
    return _finish_reward_result(result, challenges)


def claim_reward_cases(account_id=None):
    """Claim every claimable reward case for an account.

    Uses Kick's API with the saved login, or a throwaway Chrome window if the API refuses. Returns
    {"ok": bool, "claimed": [titles], "challenges": [...], "error": str}.
    """
    direct = _claim_reward_cases_direct(account_id)
    if direct is not None:
        return direct
    debug_print("DEBUG: Kick's API refused the reward cases request; using Chrome instead")
    driver = None
    result = {"ok": False, "claimed": [], "rewards": [], "challenges": [], "error": ""}
    try:
        # Headless Chrome is refused by Kick's API; an off-screen window works.
        driver = make_chrome_driver(headless=False, visible_width=400, visible_height=300, temporary_profile=True)
        try:
            hide_window(driver, 400, 300)
        except Exception:
            pass
        driver.get("https://kick.com")
        time.sleep(1)
        _load_cookies_to_driver(driver, account_id)
        token = _session_token(driver)
        if not token:
            result["error"] = "not signed in"
            return result

        status, payload = _api_fetch(driver, GAMIFICATION_CHALLENGES_URL, "GET", token)
        if status != 200:
            result["error"] = f"challenges request returned {status}"
            return result

        challenges = parse_reward_challenges(payload)
        for challenge in challenges:
            if challenge.get("status") != "claimable":
                continue
            claim_url = f"{GAMIFICATION_CHALLENGES_URL}/{urllib.parse.quote(str(challenge['id']), safe='')}/claim"
            claim_status, claim_body = _api_fetch(driver, claim_url, "POST", token)
            _claim_challenge(challenge, claim_status, claim_body, result)
        return _finish_reward_result(result, challenges)
    except Exception as exc:
        result["error"] = str(exc)
        return result
    finally:
        if driver is not None:
            try:
                driver.quit()
            except Exception:
                pass


_RARITIES = ("common", "uncommon", "rare", "epic", "legendary", "mythic")


def _prize_from_card_url(url):
    """Name and rarity from a card image such as .../GOAT_Legendary_card_<hash>.png."""
    name = urllib.parse.unquote(str(url or "").rsplit("/", 1)[-1].split("?", 1)[0])
    name = name.rsplit(".", 1)[0]
    parts = [part for part in name.split("_") if part]
    rarity = ""
    for idx, part in enumerate(parts):
        if part.lower() in _RARITIES:
            rarity = part.lower()
            parts = parts[:idx]
            break
    else:
        parts = [part for part in parts if part.lower() != "card"][:1]
    return " ".join(parts).strip(), rarity


_ID_NAME = re.compile(r"^(?:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|[0-9a-f]{24,})$", re.I)


def _prize_kind(url):
    url = str(url or "").lower()
    if "/emotes/" in url:
        return "emote"
    if "/badges/" in url:
        return "badge"
    return ""


def readable_prize(entry):
    """Give a prize whose name is only an id (Kick sends no names) a label like "Uncommon emote"."""
    name = str(entry.get("item") or "")
    if entry.get("duplicate") or (name and not _ID_NAME.match(name)):
        return entry
    kind = entry.get("type") or _prize_kind(entry.get("image")) or "item"
    rarity = str(entry.get("rarity") or "").title()
    return {**entry, "item": f"{rarity} {kind}".strip(), "type": ""}


def reward_prize(challenge):
    """What a claimed reward case gave: item, rarity, type, image, or a duplicate's watch time."""
    winner = challenge.get("winner") if isinstance(challenge.get("winner"), dict) else {}
    consolation = challenge.get("consolation") if isinstance(challenge.get("consolation"), dict) else {}
    window = challenge.get("window") if isinstance(challenge.get("window"), dict) else {}
    image = winner.get("card_url") or winner.get("thumbnail_url") or winner.get("image_url") or ""
    url_name, url_rarity = _prize_from_card_url(image)
    if _ID_NAME.match(url_name or ""):
        url_name = ""
    nested = next((winner.get(key) for key in ("emote", "badge", "item") if isinstance(winner.get(key), dict)), {})
    name = winner.get("name") or winner.get("title") or nested.get("name") or url_name
    rarity = str(winner.get("rarity") or nested.get("rarity") or url_rarity or "").lower()
    kind = str(winner.get("type") or nested.get("type") or "").lower() or _prize_kind(
        f"{winner.get('card_url') or ''} {winner.get('thumbnail_url') or ''}")
    watch_time = winner.get("watch_time") if isinstance(winner.get("watch_time"), dict) else {}
    duplicate = bool(consolation) and not winner
    minutes = consolation.get("watch_time_minutes") or watch_time.get("watch_time_minutes") or 0
    if not name and minutes:
        name = f"+{int(minutes)} min watch time"
    return readable_prize({
        "challenge_id": str(challenge.get("id") or ""),
        "case": reward_challenge_title(challenge),
        "recurrence": challenge.get("recurrence") or "",
        "window_start": window.get("starts_at") or "",
        "item": name or ("Duplicate" if duplicate else ""),
        "rarity": "" if duplicate else rarity,
        "type": kind,
        "image": image,
        "duplicate": duplicate or (bool(consolation) and not image),
        "watch_minutes": int(minutes or 0),
    })


def fetch_category_live_channels(category_id, limit=12):
    """Live channels in a Kick category, most viewers first (non-mature first). Plain HTTP."""
    if not category_id:
        return []
    api_url = (
        f"https://web.kick.com/api/v1/livestreams?limit={int(limit)}&sort=viewer_count_desc"
        f"&category_id={urllib.parse.quote(str(category_id), safe='')}"
    )
    try:
        req = urllib.request.Request(api_url, headers=_LIVE_HEADERS)
        with urllib.request.urlopen(req, timeout=8) as resp:
            payload = json.loads(resp.read().decode("utf-8", "replace"))
    except Exception as exc:
        debug_print(f"DEBUG: Could not list live channels for category {category_id}: {exc}")
        return []
    data = payload.get("data") if isinstance(payload, dict) else None
    if isinstance(data, dict):
        data = data.get("livestreams") or []
    safe, mature = [], []
    for stream in data or []:
        if not isinstance(stream, dict):
            continue
        slug = (stream.get("channel") or {}).get("slug")
        if not slug:
            continue
        entry = {"url": f"https://kick.com/{slug}", "username": slug, "viewers": stream.get("viewer_count") or 0}
        (mature if stream.get("is_mature") else safe).append(entry)
    return safe + mature


def resolve_category_id(slug):
    """Kick's category id for a slug such as counter-strike-2. None when unknown."""
    if not slug:
        return None
    try:
        req = urllib.request.Request(
            f"https://kick.com/api/v1/subcategories/{urllib.parse.quote(str(slug), safe='')}", headers=_LIVE_HEADERS
        )
        with urllib.request.urlopen(req, timeout=8) as resp:
            payload = json.loads(resp.read().decode("utf-8", "replace"))
        return payload.get("id") if isinstance(payload, dict) else None
    except Exception as exc:
        debug_print(f"DEBUG: Could not resolve category {slug}: {exc}")
        return None


def fetch_top_live_channels(limit=12):
    """URLs of the most-watched live Kick channels (non-mature first). Plain HTTP, no Chrome."""
    api_url = f"https://web.kick.com/api/v1/livestreams?limit={int(limit)}&sort=viewer_count_desc"
    try:
        req = urllib.request.Request(api_url, headers=_LIVE_HEADERS)
        with urllib.request.urlopen(req, timeout=8) as resp:
            payload = json.loads(resp.read().decode("utf-8", "replace"))
    except Exception as exc:
        debug_print(f"DEBUG: Could not list live channels: {exc}")
        return []
    data = payload.get("data") if isinstance(payload, dict) else None
    if isinstance(data, dict):
        data = data.get("livestreams") or []
    safe, mature = [], []
    for stream in data or []:
        if not isinstance(stream, dict):
            continue
        slug = (stream.get("channel") or {}).get("slug") or stream.get("slug")
        if not slug:
            continue
        (mature if stream.get("is_mature") else safe).append(f"https://kick.com/{slug}")
    return safe + mature


def normalize_channel_url(value):
    """'name', 'kick.com/name' or a full URL -> 'https://kick.com/name' ('' when empty)."""
    value = (value or "").strip()
    if not value:
        return ""
    slug = _kick_username_from_url(value if "://" in value else f"https://{value}" if "kick.com" in value else f"https://kick.com/{value.lstrip('@/')}")
    return f"https://kick.com/{slug}" if slug else ""
