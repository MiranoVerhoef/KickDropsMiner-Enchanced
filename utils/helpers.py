"""Helper utility functions"""
import os
import sys
import shutil
from urllib.parse import urlparse

# Global debug config reference (set when App initializes)
_DEBUG_CONFIG = None

def set_debug_config(config):
    """Set the global debug config reference"""
    global _DEBUG_CONFIG
    _DEBUG_CONFIG = config

def debug_print(*args, **kwargs):
    """Print debug messages only if debug mode is enabled"""
    if _DEBUG_CONFIG and _DEBUG_CONFIG.debug:
        print(*args, **kwargs)


def _resolve_app_dir():
    """Directory that contains bundled resources/assets."""
    if getattr(sys, "frozen", False):
        return getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def _resolve_data_dir(resource_dir):
    """Writable directory used for config, cookies and persistent Chrome data.

    The WinUI app sets KDM_DATA_DIR (normally %LOCALAPPDATA%/KickDropsMiner) so user
    data survives reinstalls and never lives inside the install folder.
    """
    override = os.environ.get("KDM_DATA_DIR")
    if override:
        os.makedirs(override, exist_ok=True)
        return override
    data_dir = resource_dir
    if getattr(sys, "frozen", False):
        # Store alongside the executable for a fully portable setup
        data_dir = os.path.dirname(sys.executable)
    try:
        os.makedirs(data_dir, exist_ok=True)
    except Exception:
        # Fallback to a writable location if the portable directory is locked
        fallback = os.environ.get("APPDATA") or resource_dir
        data_dir = os.path.join(fallback, "KickDropsMiner") if fallback != resource_dir else resource_dir
        os.makedirs(data_dir, exist_ok=True)
    return data_dir


def _migrate_portable_data(resource_dir, data_dir, folders=("cookies", "chrome_data"), files=("config.json",)):
    """Copies existing config/cookies from an older data folder on first run.

    Data is copied, never moved, so an older version keeps working.
    """
    if not resource_dir or not os.path.isdir(resource_dir):
        return
    if os.path.normcase(os.path.abspath(resource_dir)) == os.path.normcase(os.path.abspath(data_dir)):
        return

    # Copy files once so prior installs keep their data
    for name in files:
        src = os.path.join(resource_dir, name)
        dst = os.path.join(data_dir, name)
        if os.path.exists(src) and not os.path.exists(dst):
            try:
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                shutil.copy2(src, dst)
            except Exception:
                pass

    # Copy folders only if the new ones are empty
    for folder in folders:
        src = os.path.join(resource_dir, folder)
        dst = os.path.join(data_dir, folder)
        if not os.path.isdir(src):
            continue
        try:
            has_existing = False
            if os.path.isdir(dst):
                with os.scandir(dst) as entries:
                    has_existing = any(entries)
        except Exception:
            has_existing = False
        if has_existing:
            continue
        try:
            shutil.copytree(src, dst, dirs_exist_ok=True)
        except Exception:
            pass


# Initialize paths
APP_DIR = _resolve_app_dir()
DATA_DIR = _resolve_data_dir(APP_DIR)
if os.environ.get("KDM_DATA_DIR"):
    # Chrome profiles are not copied: each account now gets its own profile
    # and cookies are loaded from the cookie files.
    _migrate_portable_data(
        os.environ.get("KDM_LEGACY_DATA_DIR"),
        DATA_DIR,
        folders=("cookies",),
        files=("config.json", "winui_drops_cache.json"),
    )
else:
    _migrate_portable_data(APP_DIR, DATA_DIR)
COOKIES_DIR = os.path.join(DATA_DIR, "cookies")
CONFIG_FILE = os.path.join(DATA_DIR, "config.json")
CHROME_DATA_DIR = os.path.join(DATA_DIR, "chrome_data")
CHROME_TEMP_DIR = os.path.join(CHROME_DATA_DIR, "tmp")
CHROME_ACCOUNTS_DIR = os.path.join(CHROME_DATA_DIR, "accounts")

os.makedirs(COOKIES_DIR, exist_ok=True)
os.makedirs(CHROME_DATA_DIR, exist_ok=True)


def _safe_path_part(value):
    return "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in str(value)) or "default"


def chrome_profile_for_account(account_id):
    """Persistent Chrome profile folder for one Kick account."""
    path = os.path.join(CHROME_ACCOUNTS_DIR, _safe_path_part(account_id or "default"))
    os.makedirs(path, exist_ok=True)
    return path


def domain_from_url(url):
    """Extract domain from URL"""
    p = urlparse(url)
    return p.netloc


def cookie_file_for_domain(domain):
    """Get cookie file path for a domain"""
    safe = domain.replace(":", "_")
    return os.path.join(COOKIES_DIR, f"{safe}.json")


def cookie_file_for_account(domain, account_id=None):
    """Get cookie file path for a domain and optional account."""
    if not account_id:
        return cookie_file_for_domain(domain)
    safe_domain = domain.replace(":", "_")
    safe_account = str(account_id).replace(":", "_").replace("/", "_").replace("\\", "_")
    account_dir = os.path.join(COOKIES_DIR, "accounts", safe_account)
    os.makedirs(account_dir, exist_ok=True)
    return os.path.join(account_dir, f"{safe_domain}.json")


def _kick_username_from_url(url: str):
    """Extract Kick username from URL"""
    try:
        p = urlparse(url)
        if "kick.com" not in p.netloc:
            return None
        username = p.path.strip("/").split("/")[0]
        return username or None
    except Exception:
        return None

