"""Browser automation and cookie management"""
import json
import os
import re
import shutil
import socket
import subprocess
import tempfile
import time
import undetected_chromedriver as uc
from selenium.webdriver.common.by import By
from utils.helpers import cookie_file_for_account, cookie_file_for_domain, CHROME_DATA_DIR, CHROME_TEMP_DIR


class CookieManager:
    """Manages browser cookies for authentication"""
    
    @staticmethod
    def save_cookies(driver, domain, account_id=None):
        """Save cookies from driver to file"""
        path = cookie_file_for_account(domain, account_id)
        cookies = driver.get_cookies()
        with open(path, "w", encoding="utf-8") as f:
            json.dump(cookies, f, indent=2)
        return path

    @staticmethod
    def load_cookies(driver, domain, account_id=None):
        """Load cookies from file into driver"""
        path = cookie_file_for_account(domain, account_id)
        if not os.path.exists(path):
            # Fallback to the legacy single-account cookie file.
            path = cookie_file_for_domain(domain)
        if not os.path.exists(path):
            return False
        with open(path, "r", encoding="utf-8") as f:
            cookies = json.load(f)
        for c in cookies:
            # Fix certain fields that cause problems
            if "expiry" in c and c["expiry"] is None:
                del c["expiry"]
            try:
                driver.add_cookie(c)
            except Exception:
                pass
        return True

    @staticmethod
    def import_from_browser(domain: str, account_id=None) -> bool:
        """Attempts to import existing cookies from browsers (Chrome/Edge/Firefox)
        using browser_cookie3. Returns True if a file was written.
        """
        try:
            import browser_cookie3 as bc3  # type: ignore
        except Exception:
            return False

        try:
            cj = bc3.load(domain_name=domain)
        except Exception:
            cj = None

        if not cj:
            return False

        cookies = []
        try:
            for c in cj:
                if not getattr(c, "name", None):
                    continue
                cookie = {
                    "name": c.name,
                    "value": c.value,
                    "domain": getattr(c, "domain", domain) or domain,
                    "path": getattr(c, "path", "/") or "/",
                    "secure": bool(getattr(c, "secure", False)),
                }
                exp = getattr(c, "expires", None)
                if exp is not None:
                    try:
                        cookie["expiry"] = int(exp)
                    except Exception:
                        pass
                cookies.append(cookie)
        except Exception:
            return False

        if not cookies:
            return False

        path = cookie_file_for_account(domain, account_id)
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(cookies, f, indent=2)
            return True
        except Exception:
            return False


def accept_kick_cookies(driver):
    """Click Kick's cookie consent button when it appears."""
    selectors = (
        "button[data-testid='accept-cookies']",
        "button#onetrust-accept-btn-handler",
        "button[aria-label*='Accept']",
        "button[aria-label*='accept']",
    )
    for selector in selectors:
        try:
            buttons = driver.find_elements(By.CSS_SELECTOR, selector)
            for button in buttons:
                if button.is_displayed() and button.is_enabled():
                    button.click()
                    return True
        except Exception:
            pass

    xpaths = (
        "//button[contains(translate(., 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'accept')]",
        "//button[contains(translate(., 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'agree')]",
        "//button[contains(translate(., 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'allow')]",
    )
    for xpath in xpaths:
        try:
            buttons = driver.find_elements(By.XPATH, xpath)
            for button in buttons:
                if button.is_displayed() and button.is_enabled():
                    button.click()
                    return True
        except Exception:
            pass
    return False

def _chrome_executable_candidates():
    """Yield likely Chrome executables in preference order."""
    seen = set()
    candidates = []

    if os.name == "nt":
        for env_name in ("LOCALAPPDATA", "PROGRAMFILES", "PROGRAMFILES(X86)"):
            base = os.environ.get(env_name)
            if base:
                candidates.append(os.path.join(base, "Google", "Chrome", "Application", "chrome.exe"))

    for command in ("chrome", "google-chrome", "chromium", "chromium-browser"):
        path = shutil.which(command)
        if path:
            candidates.append(path)

    for path in candidates:
        normalized = os.path.normcase(os.path.abspath(path))
        if normalized in seen:
            continue
        seen.add(normalized)
        if os.path.exists(path):
            yield path


def _app_root():
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _bundled_chromedriver():
    candidates = (
        os.path.join(_app_root(), "chromedriver-win64", "chromedriver.exe"),
        os.path.join(_app_root(), "chromedriver.exe"),
    )
    for path in candidates:
        if os.path.isfile(path):
            return path
    return None


def _parse_major_version(version_text):
    match = re.search(r"(\d+)\.", version_text or "")
    if not match:
        return None
    try:
        return int(match.group(1))
    except ValueError:
        return None


def _chrome_version_from_registry():
    if os.name != "nt":
        return None

    try:
        import winreg
    except Exception:
        return None

    keys = (
        (winreg.HKEY_CURRENT_USER, r"Software\Google\Chrome\BLBeacon"),
        (winreg.HKEY_LOCAL_MACHINE, r"Software\Google\Chrome\BLBeacon"),
        (winreg.HKEY_LOCAL_MACHINE, r"Software\WOW6432Node\Google\Chrome\BLBeacon"),
    )
    for root, key_name in keys:
        try:
            with winreg.OpenKey(root, key_name) as key:
                version, _ = winreg.QueryValueEx(key, "version")
                major = _parse_major_version(str(version))
                if major:
                    return major
        except Exception:
            continue
    return None


def _chrome_version_from_executable(path):
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.run(
            [path, "--version"],
            capture_output=True,
            text=True,
            timeout=5,
            creationflags=flags,
        )
    except Exception:
        return None

    return _parse_major_version((proc.stdout or "") + " " + (proc.stderr or ""))


def _detect_chrome():
    """Return (major_version, executable_path) for installed Chrome when possible."""
    executable = next(_chrome_executable_candidates(), None)

    if os.name == "nt":
        major = _chrome_version_from_registry()
        if major:
            return major, executable

    for path in ([executable] if executable else []):
        major = _chrome_version_from_executable(path)
        if major:
            return major, path

    return None, executable


def cleanup_temp_profiles(max_age_seconds=6 * 60 * 60):
    """Remove throwaway Chrome profiles left behind by a crash."""
    if not os.path.isdir(CHROME_TEMP_DIR):
        return
    now = time.time()
    for entry in os.scandir(CHROME_TEMP_DIR):
        try:
            if entry.is_dir() and now - entry.stat().st_mtime > max_age_seconds:
                shutil.rmtree(entry.path, ignore_errors=True)
        except Exception:
            pass


def clear_stale_profile_lock(user_data_dir):
    """Remove a Chrome profile lock left by a Chrome that no longer runs.

    On Linux Chrome locks its profile with a SingletonLock link to "<hostname>-<pid>".
    A Docker container gets a new hostname when it is recreated (an image update), so
    Chrome then believes another computer uses the profile and will not start
    ("cannot connect to chrome"). Returns True when a stale lock was removed.
    """
    lock = os.path.join(user_data_dir, "SingletonLock")
    try:
        target = os.readlink(lock)
    except (OSError, AttributeError, NotImplementedError):
        return False  # no lock (or Windows, where the OS releases it)
    host, _, pid = target.rpartition("-")
    stale = host != socket.gethostname()
    if not stale:
        try:
            os.kill(int(pid), 0)
        except (ValueError, ProcessLookupError):
            stale = True
        except PermissionError:
            stale = False
    if not stale:
        return False
    for name in ("SingletonLock", "SingletonSocket", "SingletonCookie"):
        try:
            os.remove(os.path.join(user_data_dir, name))
        except OSError:
            pass
    return True


def _build_chrome_options(headless, visible_width, visible_height, user_data_dir, extension_path):
    # undetected-chromedriver refuses to reuse a ChromeOptions object, so every
    # start attempt needs a fresh one.
    opts = uc.ChromeOptions()

    if headless:
        opts.add_argument("--headless=new")
        opts.add_argument("--disable-gpu")
    else:
        opts.add_argument(f"--window-size={visible_width},{visible_height}")

    opts.add_argument("--no-sandbox")
    opts.add_argument("--disable-dev-shm-usage")
    opts.add_argument("--disable-blink-features=AutomationControlled")
    opts.add_argument("--disable-background-timer-throttling")
    opts.add_argument("--disable-backgrounding-occluded-windows")
    opts.add_argument("--disable-renderer-backgrounding")
    opts.add_argument("--disable-features=CalculateNativeWinOcclusion,IntensiveWakeUpThrottling,PasswordLeakDetection")
    # No "Save password?" prompt over Kick's sign-in form, and no OS keyring prompt on Linux.
    opts.add_argument("--password-store=basic")
    try:
        opts.add_experimental_option("prefs", {
            "credentials_enable_service": False,
            "profile.password_manager_enabled": False,
            "profile.password_manager_leak_detection": False,
        })
    except Exception:
        pass
    opts.add_argument("--autoplay-policy=no-user-gesture-required")
    opts.add_argument("--log-level=3")
    opts.add_argument("--silent")
    opts.add_argument(f"--user-data-dir={user_data_dir}")

    if extension_path:
        try:
            if extension_path.lower().endswith(".crx"):
                opts.add_extension(extension_path)
            else:
                opts.add_argument(f"--load-extension={extension_path}")
        except Exception:
            pass
    return opts


def make_chrome_driver(
    headless=True,
    visible_width=1280,
    visible_height=800,
    driver_path=None,
    extension_path=None,
    profile_dir=None,
    temporary_profile=False,
):
    """Create and configure a Chrome driver instance.

    profile_dir: persistent Chrome profile folder (one per account).
    temporary_profile: use a throwaway profile that is deleted on quit(). Use it for
    short tasks (drop list, progress sync, claiming, login) so they never collide with
    a running watcher: Chrome cannot open one profile twice.
    Without either, the legacy shared chrome_data folder is used.
    """
    temp_dir = None
    if temporary_profile:
        os.makedirs(CHROME_TEMP_DIR, exist_ok=True)
        temp_dir = tempfile.mkdtemp(prefix="kdm-", dir=CHROME_TEMP_DIR)
        user_data_dir = temp_dir
    else:
        user_data_dir = profile_dir or CHROME_DATA_DIR
    os.makedirs(user_data_dir, exist_ok=True)
    if not temporary_profile and clear_stale_profile_lock(user_data_dir):
        print(f"Removed a stale Chrome profile lock in {user_data_dir}", flush=True)

    chrome_major, chrome_executable = _detect_chrome()
    local_driver_path = driver_path if driver_path and os.path.isfile(driver_path) else _bundled_chromedriver()

    attempts = []
    first = {}
    if chrome_major:
        first["version_main"] = chrome_major
    if chrome_executable:
        first["browser_executable_path"] = chrome_executable
    if local_driver_path:
        first["driver_executable_path"] = local_driver_path
    attempts.append(first)

    second = {k: v for k, v in first.items() if k != "version_main"}
    if second != first:
        attempts.append(second)
    if {} not in attempts:
        attempts.append({})

    errors = []
    for kwargs in attempts:
        opts = _build_chrome_options(headless, visible_width, visible_height, user_data_dir, extension_path)
        try:
            driver = uc.Chrome(options=opts, **kwargs)
        except Exception as exc:
            errors.append(str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__)
            continue
        if temp_dir:
            _remove_profile_on_quit(driver, temp_dir)
        return driver

    if temp_dir:
        shutil.rmtree(temp_dir, ignore_errors=True)
    details = " | ".join(error for error in errors if error)
    raise RuntimeError(f"Could not start Chrome. Tried detected Chrome, bundled chromedriver, and default undetected-chromedriver startup. {details}")


def _remove_profile_on_quit(driver, profile_dir):
    original_quit = driver.quit
    state = {"done": False}

    def quit_and_cleanup(*args, **kwargs):
        try:
            return original_quit(*args, **kwargs)
        finally:
            if not state["done"]:
                state["done"] = True
                # Chrome can hold files for a moment after it exits.
                for _ in range(10):
                    shutil.rmtree(profile_dir, ignore_errors=True)
                    if not os.path.exists(profile_dir):
                        break
                    time.sleep(0.3)

    driver.quit = quit_and_cleanup
