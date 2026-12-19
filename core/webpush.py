"""Push notifications to the web page installed as an app (PWA) on phones and computers.

Docker only: the web interface signs each device up (Settings > Notifications > This device). The page has
to be opened over HTTPS for that; browsers allow push nowhere else. The keys and the devices live in the
data folder. Without pywebpush (the Windows app) everything here is a quiet no-op.
"""
from __future__ import annotations

import base64
import json
import os
import threading
import time

from utils.helpers import DATA_DIR

KEY_FILE = os.path.join(DATA_DIR, "webpush_key.pem")
DEVICES_FILE = os.path.join(DATA_DIR, "webpush_devices.json")
# Push services want a contact for the sender: nothing personal. pywebpush only takes a bare https
# address (no path) or a mailto: here and refuses to send anything else.
CONTACT = "https://github.com"

_lock = threading.Lock()
last_error = ""  # why the last push failed, for the log and the test button


def available():
    try:
        import pywebpush  # noqa: F401
        return True
    except ImportError:
        return False


def _b64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _ensure_key():
    """The server's own key pair (made once): devices only take pushes signed with it."""
    if os.path.exists(KEY_FILE):
        return
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    key = ec.generate_private_key(ec.SECP256R1())  # the P-256 curve web push uses
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    os.makedirs(os.path.dirname(KEY_FILE), exist_ok=True)
    with open(KEY_FILE, "wb") as handle:
        handle.write(pem)
    try:
        os.chmod(KEY_FILE, 0o600)
    except OSError:
        pass


def public_key():
    """The key the page hands to the browser when it signs up (base64url, uncompressed point)."""
    from cryptography.hazmat.primitives import serialization
    _ensure_key()
    with open(KEY_FILE, "rb") as handle:
        key = serialization.load_pem_private_key(handle.read(), password=None)
    return _b64url(key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint))


def devices():
    try:
        with open(DEVICES_FILE, encoding="utf-8") as handle:
            data = json.load(handle)
        return [d for d in data.get("devices") or [] if isinstance(d, dict) and d.get("endpoint")]
    except (OSError, ValueError, AttributeError):
        return []


def _save(found):
    os.makedirs(os.path.dirname(DEVICES_FILE), exist_ok=True)
    tmp = DEVICES_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump({"devices": found}, handle, indent=2)
    os.replace(tmp, DEVICES_FILE)


def add(subscription, name=""):
    """Sign a device up. subscription: the browser's PushSubscription as JSON."""
    endpoint = str((subscription or {}).get("endpoint") or "")
    keys = (subscription or {}).get("keys") or {}
    if not endpoint.startswith("https://") or not keys.get("p256dh") or not keys.get("auth"):
        raise ValueError("That isn't a push sign-up from a browser.")
    with _lock:
        found = [d for d in devices() if d["endpoint"] != endpoint]
        found.append({"endpoint": endpoint, "keys": {"p256dh": str(keys["p256dh"]), "auth": str(keys["auth"])},
                      "name": str(name or "Device")[:80], "added": int(time.time())})
        _save(found)
    return found


def remove(endpoint):
    with _lock:
        found = [d for d in devices() if d["endpoint"] != endpoint]
        _save(found)
    return found


def public_devices():
    """The devices for the page: no keys."""
    return [{"endpoint": d["endpoint"], "name": d.get("name") or "Device", "added": d.get("added") or 0} for d in devices()]


def send(title, message, url="./", only=None):
    """Push to every device (or the one endpoint in only). Returns how many got it.
    Devices the push service says are gone are dropped."""
    global last_error
    if not available():
        last_error = "pywebpush isn't installed"
        return 0
    from pywebpush import WebPushException, webpush
    targets = [d for d in devices() if only is None or d["endpoint"] == only]
    if not targets:
        return 0
    _ensure_key()
    payload = json.dumps({"title": title, "body": message, "url": url, "tag": f"sdm-{int(time.time() * 1000)}"})
    delivered, gone, errors = 0, [], []
    for device in targets:
        try:
            webpush({"endpoint": device["endpoint"], "keys": device["keys"]}, payload, vapid_private_key=KEY_FILE,
                    vapid_claims={"sub": CONTACT}, ttl=6 * 3600, timeout=10)
            delivered += 1
        except WebPushException as exc:
            response = getattr(exc, "response", None)
            status = getattr(response, "status_code", None)
            if status in (404, 410):
                gone.append(device["endpoint"])
            errors.append(f"{device.get('name') or 'Device'}: {status or ''} {(getattr(response, 'text', '') or str(exc))[:200]}".strip())
        except Exception as exc:  # a failed push never stops the miner
            errors.append(f"{device.get('name') or 'Device'}: {type(exc).__name__}: {exc}"[:300])
    for endpoint in gone:
        remove(endpoint)
    last_error = "; ".join(errors)
    return delivered
