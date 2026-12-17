"""Where the app keeps its files, and small URL helpers shared by the engine."""
import os
import shutil
import sys
from urllib.parse import urlparse

# ---- debug output -------------------------------------------------------------------------

_debug_source = None  # the Config whose `debug` switch decides


def set_debug_config(config):
    global _debug_source
    _debug_source = config


def debug_print(*args, **kwargs):
    if getattr(_debug_source, "debug", False):
        print(*args, **kwargs)


# ---- folders ----------------------------------------------------------------------------------


def _bundle_dir():
    """Folder of the program's own files: next to this module, or the frozen build's unpack folder."""
    if getattr(sys, "frozen", False):
        return getattr(sys, "_MEIPASS", None) or os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def _writable_data_dir(bundle_dir):
    """Folder for settings, logins and Chrome profiles.

    KDM_DATA_DIR wins (the Windows app points it at %LOCALAPPDATA%\\KickDropsMiner, Docker at
    /data). Otherwise a portable layout: next to the frozen program, or next to the sources.
    """
    chosen = os.environ.get("KDM_DATA_DIR")
    if chosen:
        os.makedirs(chosen, exist_ok=True)
        return chosen
    portable = os.path.dirname(sys.executable) if getattr(sys, "frozen", False) else bundle_dir
    try:
        os.makedirs(portable, exist_ok=True)
        return portable
    except OSError:
        roaming = os.environ.get("APPDATA")
        fallback = os.path.join(roaming, "KickDropsMiner") if roaming else bundle_dir
        os.makedirs(fallback, exist_ok=True)
        return fallback


def _same_folder(a, b):
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def _folder_has_files(path):
    try:
        with os.scandir(path) as entries:
            return any(True for _ in entries)
    except OSError:
        return False


def _migrate_portable_data(old_dir, new_dir, folders=("cookies", "chrome_data"), files=("config.json",)):
    """Bring data from an older install's folder into the new one, the first time only.

    Everything is copied, not moved, so the older version still works. A file is only copied
    when the new folder lacks it; a folder only when the new one is missing or empty.
    """
    if not old_dir or not os.path.isdir(old_dir) or _same_folder(old_dir, new_dir):
        return
    for name in files:
        source, target = os.path.join(old_dir, name), os.path.join(new_dir, name)
        if os.path.isfile(source) and not os.path.exists(target):
            try:
                os.makedirs(os.path.dirname(target), exist_ok=True)
                shutil.copy2(source, target)
            except OSError:
                pass
    for name in folders:
        source, target = os.path.join(old_dir, name), os.path.join(new_dir, name)
        if not os.path.isdir(source) or _folder_has_files(target):
            continue
        try:
            shutil.copytree(source, target, dirs_exist_ok=True)
        except (OSError, shutil.Error):
            pass


APP_DIR = _bundle_dir()
DATA_DIR = _writable_data_dir(APP_DIR)
if os.environ.get("KDM_DATA_DIR"):
    # An install that used to keep its data elsewhere (KDM_LEGACY_DATA_DIR). Chrome profiles
    # are not brought over: each account has its own and logins come from the cookie files.
    _migrate_portable_data(os.environ.get("KDM_LEGACY_DATA_DIR"), DATA_DIR,
                           folders=("cookies",), files=("config.json", "winui_drops_cache.json"))
else:
    _migrate_portable_data(APP_DIR, DATA_DIR)

CONFIG_FILE = os.path.join(DATA_DIR, "config.json")
COOKIES_DIR = os.path.join(DATA_DIR, "cookies")
CHROME_DATA_DIR = os.path.join(DATA_DIR, "chrome_data")
CHROME_TEMP_DIR = os.path.join(CHROME_DATA_DIR, "tmp")
CHROME_ACCOUNTS_DIR = os.path.join(CHROME_DATA_DIR, "accounts")
for _folder in (COOKIES_DIR, CHROME_DATA_DIR):
    os.makedirs(_folder, exist_ok=True)


def _file_safe(text, keep="-_."):
    """A name that is safe as one path part (letters, digits and `keep`; anything else becomes _)."""
    cleaned = "".join(c if c.isalnum() or c in keep else "_" for c in str(text))
    return cleaned or "default"


def chrome_profile_for_account(account_id):
    """The Chrome profile folder that belongs to one Kick account (created when missing)."""
    folder = os.path.join(CHROME_ACCOUNTS_DIR, _file_safe(account_id or "default"))
    os.makedirs(folder, exist_ok=True)
    return folder


# ---- logins and URLs -----------------------------------------------------------------------------


def domain_from_url(url):
    """'kick.com' for 'https://kick.com/xqc'; includes a port when the URL has one."""
    return urlparse(url).netloc


def cookie_file_for_domain(domain):
    """The shared login file for a site (from before accounts existed)."""
    return os.path.join(COOKIES_DIR, domain.replace(":", "_") + ".json")


def cookie_file_for_account(domain, account_id=None):
    """The login file for one account on a site; the shared one when no account is given."""
    if not account_id:
        return cookie_file_for_domain(domain)
    folder = os.path.join(COOKIES_DIR, "accounts", str(account_id).translate(str.maketrans(":/\\", "___")))
    os.makedirs(folder, exist_ok=True)
    return os.path.join(folder, domain.replace(":", "_") + ".json")


def _kick_username_from_url(url):
    """'xqc' for 'https://kick.com/xqc/...'; None for other sites or a bare kick.com."""
    try:
        parts = urlparse(url)
    except (TypeError, ValueError, AttributeError):
        return None
    if "kick.com" not in (parts.netloc or ""):
        return None
    first = parts.path.strip("/").split("/")[0]
    return first or None
