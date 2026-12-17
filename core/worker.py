"""StreamWorker class for managing individual stream watching"""
import json
import threading
from urllib.parse import urlparse
import time
import random
import re
from selenium.webdriver.common.by import By
from selenium.webdriver.common.action_chains import ActionChains

from utils.helpers import domain_from_url, debug_print, _kick_username_from_url
from .browser import make_chrome_driver, CookieManager, accept_kick_cookies
from .hidden_window import hide_window


class StreamWorker(threading.Thread):
    """Manages individual stream watching in a separate thread"""
    
    def __init__(
        self,
        url,
        minutes_target,
        on_update=None,
        on_finish=None,
        stop_event=None,
        driver_path=None,
        extension_path=None,
        hide_player=False,
        mute=True,
        mini_player=False,
        force_160p=False,
        stream_quality="160",
        offline_fresh_checks_to_switch=2,
        required_category_id=None,
        campaign_id=None,
        cumulative_time_callback=None,
        account_id=None,
        profile_dir=None,
    ):
        super().__init__(daemon=True)
        self.profile_dir = profile_dir
        self.url = url
        self.minutes_target = minutes_target
        self.on_update = on_update
        self.on_finish = on_finish
        self.stop_event = stop_event or threading.Event()
        self.elapsed_seconds = 0
        self.driver = None
        self.driver_path = driver_path
        self.extension_path = extension_path
        self.hide_player = hide_player
        # Docker: a slot on the virtual screen the viewer shows (None = normal placement).
        self.viewer_index = None
        self.mute = mute
        self.mini_player = mini_player
        self.force_160p = force_160p
        self.stream_quality = str(stream_quality or ("160" if force_160p else "160"))
        self.completed = False
        self.error = None  # why the player stopped, when it stopped on an error
        self.ended_because_offline = False
        self.ended_because_wrong_category = False
        self.required_category_id = required_category_id
        # Ask Kick every few minutes whether this stream still earns the drop.
        self.campaign_id = campaign_id
        self.ended_because_not_counting = False
        self._last_counts_check = 0.0
        self._counts_check_interval = 300
        self._not_counting_checks = 0
        self.cumulative_time_callback = cumulative_time_callback
        self.account_id = account_id
        self._offline_fresh_checks = 0
        self.offline_fresh_checks_to_switch = max(0, int(offline_fresh_checks_to_switch or 0))
        # Anti rate-limit: cache "is live" checks
        self._last_live_check = 0.0
        self._last_live_value = None
        self._live_check_interval = 10  # seconds (reduced for faster detection)
        self._last_live_source = "unknown"  # api | dom | unknown
        # Category check interval (check every 30 seconds)
        self._last_category_check = 0.0
        self._category_check_interval = 30  # seconds
        self._last_quality_apply = 0.0
        self._quality_apply_until = 0.0
        self._elapsed_fraction = 0.0

    def run(self):
        """Main worker loop"""
        domain = domain_from_url(self.url)
        try:
            # Kick never lets headless Chrome past its "please wait" check, so the
            # hidden player is a real window kept off-screen (see _position_driver).
            use_headless = False

            self._log("Opening Chrome")
            self.driver = make_chrome_driver(
                headless=use_headless,
                driver_path=self.driver_path,
                extension_path=self.extension_path,
                profile_dir=self.profile_dir,
            )

            if not use_headless:
                self._position_driver()

            # The stream's own site first (to load its cookies), with the stream URL's scheme.
            scheme = urlparse(self.url).scheme or "https"
            base = f"{scheme}://{domain}" if domain else "about:blank"
            if domain:
                self.driver.get(base)
                CookieManager.load_cookies(self.driver, domain, self.account_id)
                
                # Set stream quality in session storage BEFORE navigating to stream URL.
                if self.stream_quality in {"160", "320", "480", "720", "1080"}:
                    try:
                        self.driver.execute_script(
                            "sessionStorage.setItem('stream_quality', arguments[0]);"
                            "localStorage.setItem('stream_quality', arguments[0]);",
                            self.stream_quality,
                        )
                    except Exception as e:
                        print(f"Error setting stream_quality: {e}")

                if not self._driver_has_window():
                    debug_print("DEBUG: Chrome window closed during stream quality setup; restarting driver once")
                    try:
                        self.driver.quit()
                    except Exception:
                        pass
                    self.driver = make_chrome_driver(
                        headless=use_headless,
                        driver_path=self.driver_path,
                        extension_path=self.extension_path,
                        profile_dir=self.profile_dir,
                    )
                    if not use_headless:
                        self._position_driver()
                    self.driver.get(base)
                    CookieManager.load_cookies(self.driver, domain, self.account_id)
            
            self._log(f"Chrome is open; loading {self.url}")
            self.driver.get(self.url)
            
            # Wait for page to load (give it time for stream to initialize)
            time.sleep(5)
            if self.hidden_window:
                # Chrome can show its window again while loading; hide it once more.
                self._position_driver()
            try:
                accept_kick_cookies(self.driver)
            except Exception:
                pass

            self._quality_apply_until = time.time() + 75
            self.apply_stream_quality(force=True)

            try:
                self.ensure_player_state()
            except Exception:
                pass

            last_report = 0
            last_tick = time.monotonic()
            while not self.stop_event.is_set():
                now_tick = time.monotonic()
                tick_seconds = max(0.0, now_tick - last_tick)
                last_tick = now_tick
                prev_live_check = self._last_live_check
                live = self.is_stream_live()
                fresh_check = self._last_live_check != prev_live_check
                player_active = None
                try:
                    player_active = self.ensure_player_state()
                except Exception:
                    pass
                try:
                    self.apply_stream_quality()
                except Exception:
                    pass

                if fresh_check:
                    if live is True:
                        self._offline_fresh_checks = 0
                    elif live is False:
                        self._offline_fresh_checks += 1

                if (
                    live is False
                    and self.offline_fresh_checks_to_switch
                    and self._offline_fresh_checks >= self.offline_fresh_checks_to_switch
                ):
                    self.ended_because_offline = True
                    break
                
                # Check category if required (every 30 seconds)
                if self.required_category_id and live:
                    now = time.time()
                    if now - self._last_category_check >= self._category_check_interval:
                        self._last_category_check = now
                        current_category_id = self.get_streamer_category_id()
                        if current_category_id is not None and current_category_id != self.required_category_id:
                            debug_print(f"DEBUG: Streamer changed category from {self.required_category_id} to {current_category_id}, switching...")
                            self.ended_because_wrong_category = True
                            break
                
                if self.campaign_id and live and self._stream_stopped_counting():
                    self.ended_because_not_counting = True
                    break

                self._record_playback_interval(tick_seconds, live, player_active)
                if time.time() - last_report >= 1:
                    last_report = time.time()
                    if self.on_update:
                        self.on_update(self.elapsed_seconds, live)
                
                # Check completion: for global drops, use cumulative time; otherwise use individual time
                if self.minutes_target:
                    if self.cumulative_time_callback:
                        # Global drop - check cumulative time
                        current_cumulative = self.cumulative_time_callback()
                        if current_cumulative >= self.minutes_target * 60:
                            self.completed = True
                            break
                    else:
                        # Regular drop - use individual time
                        if self.elapsed_seconds >= self.minutes_target * 60:
                            self.completed = True
                            break
                time.sleep(1)
        except Exception as e:
            self.error = str(e) or type(e).__name__
            print("StreamWorker error:", e, flush=True)
            self._log(f"Player stopped: {e}")
        finally:
            try:
                if self.driver:
                    self.driver.quit()
            except Exception:
                pass
            try:
                if self.on_finish:
                    self.on_finish(self.elapsed_seconds, self.completed)
            except Exception:
                pass

    def _record_playback_interval(self, seconds, live, player_active):
        if live is not True or player_active is not True:
            return
        self._elapsed_fraction += max(0.0, float(seconds or 0))
        whole_seconds = int(self._elapsed_fraction)
        if whole_seconds:
            self.elapsed_seconds += whole_seconds
            self._elapsed_fraction -= whole_seconds

    def _log(self, message):
        """Report to the app's log (set by the backend as worker.on_log)."""
        callback = getattr(self, "on_log", None)
        if callback:
            try:
                callback(message)
            except Exception:
                pass

    @property
    def hidden_window(self):
        return bool(self.hide_player) and not self.mini_player

    def _viewer_rect(self, index):
        # Side by side when several accounts watch at once.
        self.driver.set_window_rect(x=20 + (index % 3) * 520, y=20 + (index // 3) * 420, width=500, height=400)

    def _position_driver(self):
        try:
            if self.viewer_index is not None:
                self._viewer_rect(self.viewer_index)
            elif self.hidden_window:
                hidden = hide_window(self.driver)
                debug_print(f"DEBUG: Hidden player window ({hidden} Chrome window(s) removed from the taskbar)")
            elif self.mini_player:
                self.driver.set_window_size(360, 360)
                self.driver.set_window_position(20, 20)
            else:
                # Always bring the main Chrome window back on-screen so it can be moved.
                self.driver.set_window_position(60, 60)
        except Exception:
            pass

    def show_on_screen(self, show, index=0):
        """Put the player on the (virtual) screen so the viewer can see it, or hide it again."""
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

    def apply_stream_quality(self, force=False):
        """Persist and apply the requested Kick player quality when the player exposes controls."""
        if not self.driver or self.stream_quality not in {"160", "320", "480", "720", "1080"}:
            return

        now = time.time()
        if not force and (now > self._quality_apply_until or now - self._last_quality_apply < 10):
            return
        self._last_quality_apply = now

        quality = str(self.stream_quality)
        label = f"{quality}p"
        try:
            self.driver.execute_script(
                """
                const value = arguments[0];
                const label = `${value}p`;
                const keys = [
                  'stream_quality', 'video_quality', 'player_quality', 'quality',
                  'preferred_quality', 'playback_quality', 'resolution',
                  'kick_stream_quality', 'kick_video_quality', 'kick_player_quality',
                  'kick:stream_quality', 'kick:video_quality', 'kick:player:quality',
                  'kick:player:qualityLabel'
                ];
                for (const store of [window.localStorage, window.sessionStorage]) {
                  for (const key of keys) {
                    try {
                      store.setItem(key, value);
                      store.setItem(`${key}_label`, label);
                    } catch (e) {}
                  }
                }
                try { window.dispatchEvent(new StorageEvent('storage', { key: 'stream_quality', newValue: value })); } catch (e) {}
                """,
                quality,
            )
        except Exception:
            pass

        # Visible-player fallback: open the settings/quality menu and click "320p", "480p", etc.
        try:
            ActionChains(self.driver).move_by_offset(1, 1).perform()
        except Exception:
            pass

        menu_opened = False
        settings_xpaths = (
            "//button[contains(translate(@aria-label, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'quality')]",
            "//button[contains(translate(@aria-label, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'settings')]",
            "//*[@role='button' and contains(translate(@aria-label, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'quality')]",
            "//*[@role='button' and contains(translate(@aria-label, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'settings')]",
            "//*[self::button or @role='button'][.//*[name()='svg']][last()]",
        )
        for xpath in settings_xpaths:
            try:
                buttons = self.driver.find_elements(By.XPATH, xpath)
                for button in reversed(buttons[-6:]):
                    if hasattr(button, "is_displayed") and not button.is_displayed():
                        continue
                    self.driver.execute_script("arguments[0].click();", button)
                    menu_opened = True
                    time.sleep(0.35)
                    break
            except Exception:
                continue
            if menu_opened:
                break

        quality_xpaths = (
            f"//*[self::button or @role='button' or self::div or self::span][normalize-space()='{label}']",
            f"//*[self::button or @role='button' or self::div or self::span][contains(normalize-space(), '{label}')]",
        )
        for xpath in quality_xpaths:
            try:
                options = self.driver.find_elements(By.XPATH, xpath)
                for option in options:
                    if hasattr(option, "is_displayed") and not option.is_displayed():
                        continue
                    self.driver.execute_script("arguments[0].scrollIntoView({block:'center'});", option)
                    time.sleep(0.1)
                    self.driver.execute_script("arguments[0].click();", option)
                    debug_print(f"DEBUG: Applied stream quality {label}")
                    return
            except Exception:
                continue

    def stop(self):
        """Stop the worker"""
        self.stop_event.set()
        try:
            if self.driver:
                self.driver.quit()
                self.driver = None
        except Exception:
            pass
    
    def _stream_stopped_counting(self):
        """True after Kick said twice in a row (minutes apart) that this stream does not earn the drop."""
        now = time.time()
        if now - self._last_counts_check < self._counts_check_interval:
            return False
        self._last_counts_check = now
        try:
            from .api import stream_counts_for_campaign
            counts = stream_counts_for_campaign(self.url, self.campaign_id, self.account_id)
        except Exception:
            counts = None
        if counts is False:
            self._not_counting_checks += 1
            # Check again soon to confirm before switching.
            self._last_counts_check = now - self._counts_check_interval + 60
        elif counts is True:
            self._not_counting_checks = 0
        return self._not_counting_checks >= 2

    def get_streamer_category_id(self):
        """Get the current category ID of the streamer's livestream"""
        if not self.driver:
            return None
        
        try:
            from .api import kick_channel_category_id  # direct API first; the page is the fallback
            category_id = kick_channel_category_id(self.url)
            if category_id is not None:
                return category_id
        except Exception:
            pass
        try:
            username = _kick_username_from_url(self.url)
            if not username:
                return None
            
            api_url = f"https://kick.com/api/v2/channels/{username}"
            script = """
            const cb = arguments[arguments.length - 1];
            fetch(arguments[0], { credentials: 'include', cache: 'no-store', headers: { 'Accept': 'application/json' } })
              .then(r => r.text())
              .then(t => cb(t))
              .catch(e => cb(JSON.stringify({ error: String(e) })));
            """
            try:
                self.driver.set_script_timeout(10)
            except Exception:
                pass
            text = self.driver.execute_async_script(script, api_url)
            data = json.loads(text) if text else None
            if isinstance(data, dict) and not data.get("error"):
                livestream = data.get("livestream")
                if livestream and livestream.get("is_live"):
                    categories = livestream.get("categories", [])
                    if categories and len(categories) > 0:
                        # Return the first category's ID
                        return categories[0].get("id")
        except Exception as e:
            debug_print(f"DEBUG: Error getting streamer category: {e}")
        return None

    def is_stream_live(self):
        """Check if the stream is currently live"""
        now = time.time()
        # Cache API checks to reduce rate-limit risk
        if now - self._last_live_check < self._live_check_interval:
            return self._last_live_value
        try:
            # Kick's API directly first (shared 20 s cache with the queue); the page is the fallback.
            from .api import kick_live_status_by_api
            direct = kick_live_status_by_api(self.url)
            if direct is not None:
                self._last_live_value = direct
                self._last_live_source = "api"
                self._last_live_check = now
                return direct
        except Exception:
            pass
        try:
            username = _kick_username_from_url(self.url)
            if username:
                try:
                    api_url = f"https://kick.com/api/v2/channels/{username}"
                    script = """
                    const cb = arguments[arguments.length - 1];
                    fetch(arguments[0], { credentials: 'include', cache: 'no-store', headers: { 'Accept': 'application/json' } })
                      .then(r => r.text())
                      .then(t => cb(t))
                      .catch(e => cb(JSON.stringify({ error: String(e) })));
                    """
                    try:
                        self.driver.set_script_timeout(10)
                    except Exception:
                        pass
                    text = self.driver.execute_async_script(script, api_url)
                    data = json.loads(text) if text else None
                    if isinstance(data, dict) and not data.get("error"):
                        livestream = data.get("livestream")
                        is_live = bool(livestream and livestream.get("is_live"))
                        self._last_live_value = is_live
                        self._last_live_source = "browser_api"
                        return is_live
                except Exception:
                    pass

                # Fallback: extract app state from the page (when available) and look for is_live.
                try:
                    state_text = self.driver.execute_script(
                        """
                        try {
                          const next = document.getElementById('__NEXT_DATA__');
                          if (next && next.textContent) return next.textContent;
                          if (window.__NUXT__) return JSON.stringify(window.__NUXT__);
                        } catch (e) {}
                        return null;
                        """
                    )
                    if isinstance(state_text, str) and state_text:
                        m = re.search(r"\"is_live\"\\s*:\\s*(true|false)", state_text, re.IGNORECASE)
                        if m:
                            is_live = m.group(1).lower() == "true"
                            self._last_live_value = is_live
                            self._last_live_source = "page_state"
                            return is_live
                except Exception:
                    pass

            # Last-resort DOM heuristic: only try to detect offline (avoid false positives on generic 'LIVE' text).
            try:
                body = self.driver.find_element(By.TAG_NAME, "body").text.upper()
                offline_markers = (
                    "OFFLINE",
                    "IS OFFLINE",
                    "CHANNEL IS OFFLINE",
                    "NOT LIVE",
                    "HORS LIGNE",
                    "N'EST PAS EN DIRECT",
                )
                if any(m in body for m in offline_markers):
                    self._last_live_value = False
                    self._last_live_source = "dom_offline"
                    return False
            except Exception:
                pass

            self._last_live_source = "unknown"
            return self._last_live_value
        except Exception:
            self._last_live_value = None
            self._last_live_source = "unknown"
            return False
        finally:
            # Add slight jitter to desync multiple workers
            jitter = random.uniform(-3, 3)
            base_interval = 8 if self._last_live_value is True else 5
            self._live_check_interval = max(4, base_interval + jitter)
            self._last_live_check = now

    def ensure_player_state(self):
        """Apply player settings and report whether video playback is advancing."""
        try:
            # The hidden player hides the whole window instead: a 1px invisible video
            # may be paused by Chrome and stop counting watch time.
            hide = "false"
            muted = "true" if self.mute else "false"
            volume = "0" if self.mute else "1"
            mini = "true" if self.mini_player else "false"
            js = f"""
            return (function(){{
              var v = document.querySelector('video');
              if (v) {{
                try {{ v.muted = {muted}; v.volume = {volume}; }} catch(e) {{}}
                if (v.paused) {{
                  try {{ v.play().catch(function(){{}}); }} catch(e) {{}}
                }}
                if ({hide}) {{
                  v.style.opacity='0';
                  v.style.width='1px';
                  v.style.height='1px';
                  v.style.position='fixed';
                  v.style.bottom='0';
                  v.style.right='0';
                  v.style.pointerEvents='none';
                }} else if ({mini}) {{
                  v.style.opacity='1';
                  v.style.width='100px';
                  v.style.height='100px';
                  v.style.position='fixed';
                  v.style.bottom='6px';
                  v.style.right='6px';
                  v.style.pointerEvents='none';
                  v.style.zIndex='999999';
                }} else {{
                  v.style.opacity='';
                  v.style.width='';
                  v.style.height='';
                  v.style.position='';
                  v.style.bottom='';
                  v.style.right='';
                  v.style.pointerEvents='';
                }}
                return !v.paused && v.readyState >= 2;
              }}
              return null;
            }})();
            """
            return self.driver.execute_script(js)
        except Exception:
            return None

