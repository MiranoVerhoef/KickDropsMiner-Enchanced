"""A player: one Chrome that watches one stream and counts the time Kick should credit."""
import json
import random
import threading
import time
from urllib.parse import urlparse

from utils.helpers import _kick_username_from_url, debug_print, domain_from_url

from . import api as kick_api
from .browser import CookieManager, accept_kick_cookies, make_chrome_driver
from .hidden_window import hide_window

QUALITIES = ("160", "320", "480", "720", "1080")
TICK_SECONDS = 2  # how often a running player is checked
PLAYBACK_WAIT_SECONDS = 20  # after opening the stream, how long to wait for the video to play
QUALITY_WINDOW_SECONDS = 75  # the quality is (re)applied this long after the stream opens

# Mutes, keeps playing, sizes the video for the mini player; returns whether it plays (null: no video).
_PLAYER_SCRIPT = """
const [muted, mini] = arguments;
const v = document.querySelector('video');
if (!v) return null;
try { v.muted = muted; v.volume = muted ? 0 : 1; } catch (e) {}
if (v.paused) { try { v.play().catch(() => {}); } catch (e) {} }
const style = mini
  ? {opacity: '1', width: '100px', height: '100px', position: 'fixed', bottom: '6px', right: '6px',
     pointerEvents: 'none', zIndex: '999999'}
  : {opacity: '', width: '', height: '', position: '', bottom: '', right: '', pointerEvents: '', zIndex: ''};
Object.assign(v.style, style);
return !v.paused && v.readyState >= 2;
"""

# Asks Kick from inside the page (the browser's own login and Cloudflare pass), then the page's
# data, then visible "offline" text. Calls back {live, category} with what it could tell.
_PAGE_STATUS_SCRIPT = """
const [apiUrl, done] = [arguments[0], arguments[arguments.length - 1]];
const fromChannel = (data) => {
  const stream = data && data.livestream;
  const live = !!(stream && stream.is_live);
  const category = live && stream.categories && stream.categories.length ? stream.categories[0].id : null;
  return {live, category, source: 'browser_api'};
};
const fromPage = () => {
  try {
    const next = document.getElementById('__NEXT_DATA__');
    const text = next && next.textContent ? next.textContent : (window.__NUXT__ ? JSON.stringify(window.__NUXT__) : '');
    const match = /"is_live"\\s*:\\s*(true|false)/i.exec(text || '');
    if (match) return {live: match[1].toLowerCase() === 'true', category: null, source: 'page_state'};
  } catch (e) {}
  const body = (document.body && document.body.innerText || '').toUpperCase();
  const offline = ['OFFLINE', 'IS OFFLINE', 'CHANNEL IS OFFLINE', 'NOT LIVE', 'HORS LIGNE', "N'EST PAS EN DIRECT"];
  if (offline.some((word) => body.includes(word))) return {live: false, category: null, source: 'dom_offline'};
  return {live: null, category: null, source: 'unknown'};
};
if (!apiUrl) { done(fromPage()); return; }
fetch(apiUrl, {credentials: 'include', cache: 'no-store', headers: {Accept: 'application/json'}})
  .then((r) => r.json()).then((data) => done(data && !data.error ? fromChannel(data) : fromPage()))
  .catch(() => done(fromPage()));
"""

# Stores the wanted quality where Kick's player looks for it.
_QUALITY_STORAGE_SCRIPT = """
const value = arguments[0], label = value + 'p';
const keys = ['stream_quality', 'video_quality', 'player_quality', 'quality', 'preferred_quality',
  'playback_quality', 'resolution', 'kick_stream_quality', 'kick_video_quality', 'kick_player_quality',
  'kick:stream_quality', 'kick:video_quality', 'kick:player:quality', 'kick:player:qualityLabel'];
for (const store of [window.localStorage, window.sessionStorage]) {
  for (const key of keys) { try { store.setItem(key, value); store.setItem(key + '_label', label); } catch (e) {} }
}
try { window.dispatchEvent(new StorageEvent('storage', {key: 'stream_quality', newValue: value})); } catch (e) {}
"""

# Shows the player controls and opens its quality (or settings) menu. True when a menu was opened.
_OPEN_QUALITY_MENU_SCRIPT = """
const v = document.querySelector('video');
if (v) v.dispatchEvent(new MouseEvent('mousemove', {bubbles: true}));
const shown = (e) => e.offsetParent !== null && e.getClientRects().length > 0;
const buttons = [...document.querySelectorAll("button, [role='button']")].filter(shown);
const label = (e) => (e.getAttribute('aria-label') || '').toLowerCase();
const menu = buttons.find((b) => label(b).includes('quality')) || buttons.find((b) => label(b).includes('settings'));
if (!menu) return false;
menu.click();
return true;
"""

# Clicks the menu entry for the wanted quality ("480p"). True when found.
_PICK_QUALITY_SCRIPT = """
const label = arguments[0] + 'p';
const shown = (e) => e.offsetParent !== null && e.getClientRects().length > 0;
const items = [...document.querySelectorAll("button, [role='button'], [role='menuitem'], [role='option'], div, span")]
  .filter((e) => shown(e) && e.children.length <= 2);
const exact = items.find((e) => (e.textContent || '').trim() === label);
const close = exact || items.find((e) => (e.textContent || '').trim().startsWith(label));
if (!close) return false;
close.scrollIntoView({block: 'center'});
close.click();
return true;
"""


class StreamWorker(threading.Thread):
    """Watches one stream in its own Chrome until the target time, a stop, or a reason to switch.

    The backend reads `elapsed_seconds` (time Kick should have credited: only while the stream is
    live and the video really plays) and the `ended_because_*` flags after it finishes.
    """

    def __init__(self, url, minutes_target, on_update=None, on_finish=None, stop_event=None,
                 driver_path=None, extension_path=None, hide_player=False, mute=True, mini_player=False,
                 force_160p=False, stream_quality="160", offline_fresh_checks_to_switch=2,
                 required_category_id=None, campaign_id=None, cumulative_time_callback=None,
                 account_id=None, profile_dir=None):
        super().__init__(daemon=True)
        # What to watch, for whom, and for how long.
        self.url, self.account_id, self.campaign_id = url, account_id, campaign_id
        self.minutes_target, self.required_category_id = minutes_target, required_category_id
        self.cumulative_time_callback = cumulative_time_callback  # campaign-wide time, for global drops
        self.on_update, self.on_finish = on_update, on_finish
        self.stop_event = stop_event or threading.Event()
        # How Chrome and the player behave.
        self.driver_path, self.extension_path, self.profile_dir = driver_path, extension_path, profile_dir
        self.hide_player, self.mini_player, self.mute = hide_player, mini_player, mute
        self.force_160p, self.stream_quality = force_160p, str(stream_quality or "160")
        self.viewer_index = None  # Docker: the player's slot on the screen the viewer shows
        self.driver = None

        # Outcome, read by the backend.
        self.elapsed_seconds = 0
        self.completed = False
        self.error = None  # why it stopped, when it stopped on an error
        self.ended_because_offline = False
        self.ended_because_wrong_category = False
        self.ended_because_not_counting = False

        self._counted_fraction = 0.0  # part of a second not yet added to elapsed_seconds
        # Offline: switch after this many fresh "offline" answers in a row (0 = never).
        self.offline_fresh_checks_to_switch = max(0, int(offline_fresh_checks_to_switch or 0))
        self._offline_answers = 0
        # Live checks are cached a few seconds (shared with the queue's cache in api.py).
        self._last_live_check = 0.0
        self._last_live_value = None
        self._live_check_interval = 10
        self._last_live_source = "unknown"  # api | browser_api | page_state | dom_offline | unknown
        self._category_check_interval = 30
        self._last_category_check = 0.0
        # Kick is asked every few minutes whether this stream still earns the drop.
        self._counts_check_interval = 300
        self._last_counts_check = 0.0
        self._not_counting_checks = 0
        self._quality_until = 0.0
        self._quality_done = False
        self._last_quality_try = 0.0

    # ---- reporting ----------------------------------------------------------------------------

    def _log(self, message):
        """A line in the app's log (the backend sets worker.on_log)."""
        report = getattr(self, "on_log", None)
        if report:
            try:
                report(message)
            except Exception:
                pass

    def _record_playback_interval(self, seconds, live, player_active):
        """Count `seconds` of watching, but only while the stream is live and the video plays."""
        if live is not True or player_active is not True:
            return
        self._counted_fraction += max(0.0, float(seconds or 0))
        whole = int(self._counted_fraction)
        if whole:
            self.elapsed_seconds += whole
            self._counted_fraction -= whole

    # ---- the window --------------------------------------------------------------------------------

    @property
    def hidden_window(self):
        """Hide player wins unless the mini player is on."""
        return bool(self.hide_player) and not self.mini_player

    def _viewer_rect(self, index):
        """Docker: a 500x400 slot on the virtual screen, three per row."""
        self.driver.set_window_rect(x=20 + (index % 3) * 520, y=20 + (index // 3) * 420, width=500, height=400)

    def _position_driver(self):
        try:
            if self.viewer_index is not None:
                self._viewer_rect(self.viewer_index)
            elif self.hidden_window:
                debug_print(f"DEBUG: hid {hide_window(self.driver)} player window(s)")
            elif self.mini_player:
                self.driver.set_window_size(360, 360)
                self.driver.set_window_position(20, 20)
            else:
                self.driver.set_window_position(60, 60)  # on screen, where it can be moved
        except Exception:
            pass

    def show_on_screen(self, show, index=0):
        """Put the player where the viewer can see it, or back where the settings want it."""
        if not self.driver:
            return False
        try:
            if show:
                self._viewer_rect(index)
            else:
                self._position_driver()
            return True
        except Exception:
            return False

    def _driver_has_window(self):
        try:
            return bool(self.driver and self.driver.window_handles)
        except Exception:
            return False

    # ---- the player --------------------------------------------------------------------------------

    def ensure_player_state(self):
        """Keep the video muted (or not), playing and sized; True when it plays, None when there is none."""
        try:
            return self.driver.execute_script(_PLAYER_SCRIPT, bool(self.mute), bool(self.mini_player))
        except Exception:
            return None

    def _wait_for_playback(self):
        """Wait until the video plays (or PLAYBACK_WAIT_SECONDS pass, or a stop)."""
        deadline = time.monotonic() + PLAYBACK_WAIT_SECONDS
        while time.monotonic() < deadline and not self.stop_event.is_set():
            if self.ensure_player_state() is True:
                return True
            self.stop_event.wait(0.5)
        return False

    def apply_stream_quality(self, force=False):
        """Ask the player for the chosen quality: stored settings, then its quality menu.

        Retried every 10 s during the first QUALITY_WINDOW_SECONDS, and not again once picked.
        """
        if not self.driver or self.stream_quality not in QUALITIES:
            return
        now = time.time()
        if not force and (self._quality_done or now > self._quality_until or now - self._last_quality_try < 10):
            return
        self._last_quality_try = now
        try:
            self.driver.execute_script(_QUALITY_STORAGE_SCRIPT, self.stream_quality)
            if self.driver.execute_script(_OPEN_QUALITY_MENU_SCRIPT):
                time.sleep(0.35)  # the menu opens with an animation
                if self.driver.execute_script(_PICK_QUALITY_SCRIPT, self.stream_quality):
                    self._quality_done = True
                    debug_print(f"DEBUG: picked {self.stream_quality}p")
        except Exception:
            pass

    # ---- asking Kick --------------------------------------------------------------------------------------

    def _ask_page(self, username):
        """Live status (and category) from inside the browser, when Kick's API did not answer."""
        if not self.driver:
            return {}
        api_url = f"https://kick.com/api/v2/channels/{username}" if username else ""
        try:
            self.driver.set_script_timeout(10)
        except Exception:
            pass
        try:
            answer = self.driver.execute_async_script(_PAGE_STATUS_SCRIPT, api_url)
        except Exception:
            return {}
        return answer if isinstance(answer, dict) else {}

    def is_stream_live(self):
        """True, False, or None when unknown. Asked at most every few seconds."""
        now = time.time()
        if now < self._last_live_check + self._live_check_interval:
            return self._last_live_value  # asked a moment ago
        try:
            answer = kick_api.kick_live_status_by_api(self.url)
            if answer is not None:
                self._last_live_value, self._last_live_source = answer, "api"
            else:
                page = self._ask_page(_kick_username_from_url(self.url))
                self._last_live_source = page.get("source") or "unknown"
                if page.get("live") is not None:
                    self._last_live_value = bool(page["live"])
        except Exception:
            self._last_live_value, self._last_live_source = None, "unknown"
        finally:
            # Spread the checks of several players; check offline streams a little sooner.
            base = 8 if self._last_live_value is True else 5
            self._live_check_interval = max(4, base + random.uniform(-3, 3))
            self._last_live_check = now
        return self._last_live_value

    def get_streamer_category_id(self):
        """The category (game) the stream is in now; None when not live or unknown."""
        if not self.driver:
            return None
        try:
            category = kick_api.kick_channel_category_id(self.url)
            if category is not None:
                return category
        except Exception:
            pass
        username = _kick_username_from_url(self.url)
        return self._ask_page(username).get("category") if username else None

    def _stream_stopped_counting(self):
        """True once Kick has said twice in a row (a minute apart) that this stream does not earn the drop."""
        now = time.time()
        if now - self._last_counts_check < self._counts_check_interval:
            return False
        self._last_counts_check = now
        try:
            counts = kick_api.stream_counts_for_campaign(self.url, self.campaign_id, self.account_id)
        except Exception:
            counts = None
        if counts is False:
            self._not_counting_checks += 1
            self._last_counts_check = now - self._counts_check_interval + 60  # confirm in a minute
        elif counts is True:
            self._not_counting_checks = 0
        return self._not_counting_checks >= 2

    # ---- running ---------------------------------------------------------------------------------------------

    def _open_chrome(self):
        self.driver = make_chrome_driver(headless=False, driver_path=self.driver_path,
                                         extension_path=self.extension_path, profile_dir=self.profile_dir)
        self._position_driver()

    def _sign_in(self, domain):
        """Open the stream's site and put the account's saved login and quality into it."""
        scheme = urlparse(self.url).scheme or "https"
        self.driver.get(f"{scheme}://{domain}")
        CookieManager.load_cookies(self.driver, domain, self.account_id)
        if self.stream_quality in QUALITIES:
            try:
                self.driver.execute_script("sessionStorage.setItem('stream_quality', arguments[0]);"
                                           "localStorage.setItem('stream_quality', arguments[0]);", self.stream_quality)
            except Exception:
                pass

    def _open_stream(self):
        domain = domain_from_url(self.url)
        self._log("Opening Chrome")
        self._open_chrome()
        if domain:
            self._sign_in(domain)
            if not self._driver_has_window():
                # Chrome sometimes closes its first window while starting; one fresh start helps.
                debug_print("DEBUG: Chrome lost its window while starting; starting it again")
                try:
                    self.driver.quit()
                except Exception:
                    pass
                self._open_chrome()
                self._sign_in(domain)
        self._log(f"Chrome is open; loading {self.url}")
        self.driver.get(self.url)
        if self.hidden_window:
            self._position_driver()  # Chrome can show its window again while a page loads
        accept_kick_cookies(self.driver)
        self._quality_until = time.time() + QUALITY_WINDOW_SECONDS
        self.apply_stream_quality(force=True)
        if not self._wait_for_playback():
            debug_print("DEBUG: the video did not start playing yet; counting starts when it does")
        accept_kick_cookies(self.driver)  # the banner can appear late

    def _between_checks(self):
        """Work a player kind does on every tick (the light player keeps its connection here)."""

    def _reason_to_switch(self, live, fresh_answer):
        """Set the matching ended_because_* flag and return True when this stream should be left."""
        if fresh_answer and live is True:
            self._offline_answers = 0
        elif fresh_answer and live is False:
            self._offline_answers += 1
        if (live is False and self.offline_fresh_checks_to_switch
                and self._offline_answers >= self.offline_fresh_checks_to_switch):
            self.ended_because_offline = True
            return True
        due = time.time() >= self._last_category_check + self._category_check_interval
        if live and self.required_category_id and due:
            self._last_category_check = time.time()
            category = self.get_streamer_category_id()
            if category not in (None, self.required_category_id):
                debug_print(f"DEBUG: stream moved from category {self.required_category_id} to {category}")
                self.ended_because_wrong_category = True
                return True
        if self.campaign_id and live and self._stream_stopped_counting():
            self.ended_because_not_counting = True
            return True
        return False

    def _target_reached(self):
        if not self.minutes_target:
            return False
        target = self.minutes_target * 60
        if self.cumulative_time_callback:  # a global drop: the campaign's total counts
            return self.cumulative_time_callback() >= target
        return self.elapsed_seconds >= target

    def _watch(self):
        last_tick = time.monotonic()
        while not self.stop_event.is_set():
            now = time.monotonic()
            tick, last_tick = now - last_tick, now
            checked_before = self._last_live_check
            live = self.is_stream_live()
            self._between_checks()
            playing = self.ensure_player_state()
            self.apply_stream_quality()
            if self._reason_to_switch(live, self._last_live_check != checked_before):
                return
            self._record_playback_interval(tick, live, playing)
            if self.on_update:
                self.on_update(self.elapsed_seconds, live)
            if self._target_reached():
                self.completed = True
                return
            self.stop_event.wait(TICK_SECONDS)

    def run(self):
        try:
            self._open_stream()
            self._watch()
        except Exception as error:
            self.error = str(error) or type(error).__name__
            print("StreamWorker error:", error, flush=True)
            self._log(f"Player stopped: {error}")
        finally:
            self._close_chrome()
            report = self.on_finish
            if report:
                try:
                    report(self.elapsed_seconds, self.completed)
                except Exception:
                    pass

    def _close_chrome(self):
        driver, self.driver = self.driver, None
        if driver is not None:
            try:
                driver.quit()
            except Exception:
                pass

    def stop(self):
        """Stop watching (from another thread): the loop ends and Chrome closes."""
        self.stop_event.set()
        self._close_chrome()
