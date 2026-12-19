"""Push notifications to the installed web app (PWA)."""
import base64
import os
import sys
import tempfile
import types
import unittest
from unittest import mock

from core import webpush

# loaded before the tests patch sys.modules, which would otherwise unload them half-way
try:
    from cryptography.hazmat.primitives import serialization  # noqa: F401
    from cryptography.hazmat.primitives.asymmetric import ec  # noqa: F401
    HAVE_CRYPTO = True
except ImportError:  # only the Docker image has it (with pywebpush)
    HAVE_CRYPTO = False


@unittest.skipUnless(HAVE_CRYPTO, "cryptography is only in the Docker image")
class WebPushTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.mkdtemp()
        self.patches = [mock.patch.object(webpush, "KEY_FILE", os.path.join(folder, "key.pem")),
                        mock.patch.object(webpush, "DEVICES_FILE", os.path.join(folder, "devices.json"))]
        for p in self.patches:
            p.start()
        self.sent = []

        class Gone(Exception):
            def __init__(self, status):
                self.response = types.SimpleNamespace(status_code=status)

        def fake_webpush(info, data, **kwargs):
            if "gone" in info["endpoint"]:
                raise Gone(410)
            self.sent.append((info["endpoint"], data, kwargs["vapid_claims"]))

        fake = types.ModuleType("pywebpush")
        fake.webpush, fake.WebPushException = fake_webpush, Gone
        self.patches.append(mock.patch.dict(sys.modules, {"pywebpush": fake}))
        self.patches[-1].start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()

    def sub(self, endpoint):
        return {"endpoint": endpoint, "keys": {"p256dh": "BAAA", "auth": "x"}}

    def test_public_key_is_made_once_and_is_an_uncompressed_point(self):
        key = webpush.public_key()
        raw = base64.urlsafe_b64decode(key + "=" * (-len(key) % 4))
        self.assertEqual((65, 4), (len(raw), raw[0]))
        self.assertEqual(key, webpush.public_key())

    def test_devices_get_the_push_and_gone_ones_are_dropped(self):
        webpush.add(self.sub("https://push.test/phone"), "iPhone · app")
        webpush.add(self.sub("https://push.test/gone"), "Old laptop")
        webpush.add(self.sub("https://push.test/phone"), "iPhone · app")  # signing up again replaces it
        self.assertEqual(2, len(webpush.devices()))
        self.assertEqual(1, webpush.send("Drop claimed", "Hoodie - Rust"))
        self.assertEqual("https://push.test/phone", self.sent[0][0])
        self.assertIn('"body": "Hoodie - Rust"', self.sent[0][1])
        self.assertTrue(self.sent[0][2]["sub"].startswith("https://"))
        self.assertEqual(["iPhone · app"], [d["name"] for d in webpush.public_devices()])
        self.assertNotIn("keys", webpush.public_devices()[0])

    def test_bad_sign_up_is_refused(self):
        with self.assertRaises(ValueError):
            webpush.add({"endpoint": "http://plain.test/x", "keys": {"p256dh": "a", "auth": "b"}})
        self.assertEqual(0, webpush.send("x", "y"))


if __name__ == "__main__":
    unittest.main()


class PwaFirstTests(unittest.TestCase):
    def run_notify(self, pwa_first, delivered):
        from core.service.notifications import NotificationsMixin
        from core import notify

        class Config:
            notify_twitch = True
            notifications = True
            notify_events = {}
            notify_pwa_first = pwa_first

        backend = NotificationsMixin()
        backend.config, backend.emit, backend._log = Config(), lambda event: None, lambda *a, **k: None
        queued, pushed = [], []

        def start_now(target, args=(), daemon=None):
            return types.SimpleNamespace(start=lambda: target(*args))

        with mock.patch.object(webpush, "devices", lambda: [{"endpoint": "https://push.test/a"}]), \
                mock.patch.object(webpush, "send", lambda *a, **k: pushed.append(a) or delivered), \
                mock.patch.object(notify, "queue", lambda *a, **k: queued.append(a)), \
                mock.patch("threading.Thread", start_now):
            backend._notify("Drop claimed", "Hoodie", "drop_claimed", "twitch")
        return len(pushed), len(queued)

    def test_both_by_default(self):
        self.assertEqual((1, 1), self.run_notify(False, 1))

    def test_pwa_first_skips_the_rest_when_a_device_got_it(self):
        self.assertEqual((1, 0), self.run_notify(True, 1))
        self.assertEqual((1, 1), self.run_notify(True, 0))  # nobody got it: Discord/Pushover after all


class ContactTests(unittest.TestCase):
    def test_contact_is_a_sub_pywebpush_accepts(self):
        # py_vapid only takes mailto: or a bare https host; anything else stops every push before it is sent
        import re
        self.assertRegex(webpush.CONTACT, re.compile(r"^https://[\w-]+\.[\w.-]+$"))
