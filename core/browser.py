"""Starting Chrome for the players and sign-ins, and moving Kick logins in and out of it."""
import functools
import json
import os
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import time

import undetected_chromedriver as uc

from utils.helpers import CHROME_DATA_DIR, CHROME_TEMP_DIR, cookie_file_for_account, cookie_file_for_domain

ENGINE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# ---- logins (cookie files) ---------------------------------------------------------------------


class CookieManager:
    """Kick logins are kept as the browser's cookies in a JSON file per account."""

    @staticmethod
    def save_cookies(driver, domain, account_id=None):
        path = cookie_file_for_account(domain, account_id)
        with open(path, "w", encoding="utf-8") as file:
            json.dump(driver.get_cookies(), file, indent=2)
        return path

    @staticmethod
    def load_cookies(driver, domain, account_id=None):
        """Put a saved login into the browser (which must be on `domain`). False when none is saved."""
        path = cookie_file_for_account(domain, account_id)
        if not os.path.exists(path):
            path = cookie_file_for_domain(domain)  # from before accounts existed
            if not os.path.exists(path):
                return False
        with open(path, "r", encoding="utf-8") as file:
            saved = json.load(file)
        for cookie in saved if isinstance(saved, list) else []:
            if not isinstance(cookie, dict):
                continue
            if cookie.get("expiry", 0) is None:
                cookie = {k: v for k, v in cookie.items() if k != "expiry"}  # Chrome refuses a null expiry
            try:
                driver.add_cookie(cookie)
            except Exception:  # one odd cookie must not stop the others
                pass
        return True


# Finds a visible cookie-consent button and clicks it, all inside the page (one round trip).
_CONSENT_SCRIPT = """
const known = ["button[data-testid='accept-cookies']", "button#onetrust-accept-btn-handler",
               "button[aria-label*='Accept']", "button[aria-label*='accept']"];
const usable = (b) => b && !b.disabled && b.offsetParent !== null && b.getClientRects().length > 0;
for (const selector of known) {
  for (const b of document.querySelectorAll(selector)) { if (usable(b)) { b.click(); return true; } }
}
for (const word of ["accept", "agree", "allow"]) {
  for (const b of document.querySelectorAll("button")) {
    if (usable(b) && (b.textContent || "").toLowerCase().includes(word)) { b.click(); return true; }
  }
}
return false;
"""


def accept_kick_cookies(driver):
    """Click Kick's cookie banner away when it shows. True when a button was clicked."""
    try:
        return bool(driver.execute_script(_CONSENT_SCRIPT))
    except Exception:
        return False


# ---- finding Chrome and chromedriver ----------------------------------------------------------------


def _chrome_paths():
    """Installed Chrome programs, most likely first, each once."""
    found, seen = [], set()
    guesses = []
    if os.name == "nt":
        for variable in ("LOCALAPPDATA", "PROGRAMFILES", "PROGRAMFILES(X86)"):
            if os.environ.get(variable):
                guesses.append(os.path.join(os.environ[variable], "Google", "Chrome", "Application", "chrome.exe"))
    guesses += [shutil.which(name) for name in ("chrome", "google-chrome", "chromium", "chromium-browser")]
    for path in filter(None, guesses):
        key = os.path.normcase(os.path.abspath(path))
        if key not in seen and os.path.exists(path):
            seen.add(key)
            found.append(path)
    return found


def _major(version_text):
    """120 for 'Google Chrome 120.0.6099.71'; None when there is no version in the text."""
    match = re.search(r"(\d+)\.\d", version_text or "")
    return int(match.group(1)) if match else None


def _version_from_registry():
    """Chrome's major version as Windows records it (no need to start Chrome)."""
    try:
        import winreg
    except ImportError:
        return None
    for hive, key_path in ((winreg.HKEY_CURRENT_USER, r"Software\Google\Chrome\BLBeacon"),
                           (winreg.HKEY_LOCAL_MACHINE, r"Software\Google\Chrome\BLBeacon"),
                           (winreg.HKEY_LOCAL_MACHINE, r"Software\WOW6432Node\Google\Chrome\BLBeacon")):
        try:
            with winreg.OpenKey(hive, key_path) as key:
                major = _major(str(winreg.QueryValueEx(key, "version")[0]))
        except OSError:
            continue
        if major:
            return major
    return None


def _version_from_program(path):
    try:
        result = subprocess.run([path, "--version"], capture_output=True, text=True, timeout=5,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return None
    return _major(f"{result.stdout or ''} {result.stderr or ''}")


@functools.lru_cache(maxsize=1)
def _installed_chrome():
    """(major version, program path) of the installed Chrome; either can be None.

    Looked up once per run: Chrome is not updated underneath a running app (an update only
    takes effect when Chrome restarts, and the app's own Chrome is started fresh each time).
    """
    paths = _chrome_paths()
    program = paths[0] if paths else None
    major = _version_from_registry() if os.name == "nt" else None
    if not major and program:
        major = _version_from_program(program)
    return major, program


def _shipped_chromedriver():
    """A chromedriver that came with the app (Windows build), if any."""
    for path in (os.path.join(ENGINE_DIR, "chromedriver-win64", "chromedriver.exe"),
                 os.path.join(ENGINE_DIR, "chromedriver.exe")):
        if os.path.isfile(path):
            return path
    return None


# ---- profiles -------------------------------------------------------------------------------------


def cleanup_temp_profiles(max_age_seconds=6 * 60 * 60):
    """Delete throwaway profiles (sign-ins, drop list) that a crash left behind."""
    if not os.path.isdir(CHROME_TEMP_DIR):
        return
    cutoff = time.time() - max_age_seconds
    for entry in os.scandir(CHROME_TEMP_DIR):
        try:
            if entry.is_dir() and entry.stat().st_mtime < cutoff:
                shutil.rmtree(entry.path, ignore_errors=True)
        except OSError:
            pass


def clear_stale_profile_lock(user_data_dir):
    """Remove a profile lock whose Chrome is gone. True when one was removed.

    On Linux Chrome marks a profile in use with a SingletonLock link to "<hostname>-<pid>".
    A recreated Docker container has a new hostname, so Chrome would think another computer
    holds the profile and refuse to start ("cannot connect to chrome").
    """
    try:
        owner = os.readlink(os.path.join(user_data_dir, "SingletonLock"))
    except (OSError, AttributeError, NotImplementedError):
        return False  # no lock, or Windows (which drops it when Chrome exits)
    host, _, pid = owner.rpartition("-")
    if host == socket.gethostname():
        try:
            os.kill(int(pid), 0)
            return False  # that Chrome still runs
        except PermissionError:
            return False  # it runs, as another user
        except (ValueError, ProcessLookupError):
            pass
    for name in ("SingletonLock", "SingletonSocket", "SingletonCookie"):
        try:
            os.remove(os.path.join(user_data_dir, name))
        except OSError:
            pass
    return True


def _delete_profile_after_quit(driver, profile_dir):
    """Make driver.quit() also delete its throwaway profile (once, even if quit is called twice)."""
    quit_chrome = driver.quit
    done = threading.Event()

    def quit_and_delete(*args, **kwargs):
        try:
            return quit_chrome(*args, **kwargs)
        finally:
            if not done.is_set():
                done.set()
                for _ in range(10):  # Chrome may hold its files for a moment after exiting
                    shutil.rmtree(profile_dir, ignore_errors=True)
                    if not os.path.exists(profile_dir):
                        break
                    time.sleep(0.3)

    driver.quit = quit_and_delete


# ---- starting Chrome -----------------------------------------------------------------------------------

_SWITCHES = (
    "--no-sandbox",
    "--disable-dev-shm-usage",
    "--disable-blink-features=AutomationControlled",
    # Keep playing at full speed when the window is hidden, covered or in the background.
    "--disable-background-timer-throttling",
    "--disable-backgrounding-occluded-windows",
    "--disable-renderer-backgrounding",
    "--disable-features=CalculateNativeWinOcclusion,IntensiveWakeUpThrottling,PasswordLeakDetection",
    "--autoplay-policy=no-user-gesture-required",
    # No "Save password?" over Kick's sign-in form, and no keyring prompt on Linux.
    "--password-store=basic",
    "--log-level=3",
    "--silent",
)
_PREFERENCES = {
    "credentials_enable_service": False,
    "profile.password_manager_enabled": False,
    "profile.password_manager_leak_detection": False,
}


def _build_chrome_options(headless, visible_width, visible_height, user_data_dir, extension_path):
    """Fresh options for one start (undetected-chromedriver will not take the same object twice)."""
    options = uc.ChromeOptions()
    if headless:
        options.add_argument("--headless=new")
        options.add_argument("--disable-gpu")
    else:
        options.add_argument(f"--window-size={visible_width},{visible_height}")
    for switch in _SWITCHES:
        options.add_argument(switch)
    try:
        options.add_experimental_option("prefs", dict(_PREFERENCES))
    except Exception:  # older undetected-chromedriver builds lack it; the switches still apply
        pass
    options.add_argument(f"--user-data-dir={user_data_dir}")
    if extension_path:
        try:
            if extension_path.lower().endswith(".crx"):
                options.add_extension(extension_path)
            else:
                options.add_argument(f"--load-extension={extension_path}")
        except Exception:  # a missing or broken extension must not stop Chrome
            pass
    return options


def _start_variants(driver_path):
    """Ways to start Chrome, best first: as detected, without forcing the version, plain."""
    major, program = _installed_chrome()
    driver = driver_path if driver_path and os.path.isfile(driver_path) else _shipped_chromedriver()
    full = {key: value for key, value in (("version_main", major), ("browser_executable_path", program),
                                          ("driver_executable_path", driver)) if value}
    variants = [full]
    without_version = {k: v for k, v in full.items() if k != "version_main"}
    for variant in (without_version, {}):
        if variant not in variants:
            variants.append(variant)
    return variants


_last_good_variant = None  # the start variant that worked last time is tried first
_variant_lock = threading.Lock()


def make_chrome_driver(headless=True, visible_width=1280, visible_height=800, driver_path=None,
                       extension_path=None, profile_dir=None, temporary_profile=False):
    """Start a Chrome the app can drive.

    profile_dir: the account's own profile (players). temporary_profile: a throwaway profile,
    deleted on quit(), for short jobs (sign-in, drop list, claims) so they never collide with a
    player: Chrome cannot open one profile twice. Neither: the old shared chrome_data folder.
    """
    global _last_good_variant
    throwaway = None
    if temporary_profile:
        os.makedirs(CHROME_TEMP_DIR, exist_ok=True)
        throwaway = tempfile.mkdtemp(prefix="kdm-", dir=CHROME_TEMP_DIR)
    user_data_dir = throwaway or profile_dir or CHROME_DATA_DIR
    os.makedirs(user_data_dir, exist_ok=True)
    if not throwaway and clear_stale_profile_lock(user_data_dir):
        print(f"Removed a stale Chrome profile lock in {user_data_dir}", flush=True)

    variants = _start_variants(driver_path)
    with _variant_lock:
        if _last_good_variant in variants:
            variants.remove(_last_good_variant)
            variants.insert(0, _last_good_variant)
    failures = []
    for variant in variants:
        options = _build_chrome_options(headless, visible_width, visible_height, user_data_dir, extension_path)
        try:
            driver = uc.Chrome(options=options, **variant)
        except Exception as error:
            text = str(error).strip()
            failures.append(text.splitlines()[0] if text else type(error).__name__)
            continue
        with _variant_lock:
            _last_good_variant = variant
        if throwaway:
            _delete_profile_after_quit(driver, throwaway)
        return driver

    if throwaway:
        shutil.rmtree(throwaway, ignore_errors=True)
    raise RuntimeError("Could not start Chrome (tried the detected Chrome, without its version, and a plain "
                       "start). " + " | ".join(f for f in failures if f))
