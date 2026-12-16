"""End-to-end check of the web sign-in with 2FA, against a copy of Kick's dialog.

Runs real Chrome (in the Docker image in CI). The page sets a half-finished
session cookie after the password, like Kick, so this fails if the code step
is skipped. Usage: python tests/e2e/login_2fa.py
"""
import functools
import http.server
import os
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from core import kick_login  # noqa: E402
from core.browser import make_chrome_driver  # noqa: E402

# Only the "done" cookie is a finished login; Kick's API is not asked in this test.
kick_login._token_works = lambda token: token == "done"

here = os.path.dirname(os.path.abspath(__file__))
server = http.server.ThreadingHTTPServer(
    ("127.0.0.1", 0), functools.partial(http.server.SimpleHTTPRequestHandler, directory=here))
threading.Thread(target=server.serve_forever, daemon=True).start()
url = f"http://127.0.0.1:{server.server_address[1]}/fake_kick_login.html"

driver = make_chrome_driver(headless=False, visible_width=900, visible_height=700, temporary_profile=True)
try:
    first = kick_login.submit_password(driver, "someone@example.com", "not-a-real-password", start_url=url)
    print("after password:", first)
    assert first["step"] == "code", f"expected the code step, got {first}"
    assert "authenticator" in first.get("message", ""), first

    second = kick_login.submit_code(driver, "123 456")
    print("after code:", second, driver.find_element("id", "out").text)
    assert second["step"] == "done", f"expected done, got {second}"
    assert driver.find_element("id", "out").text == "submitted:123456"
    print("2FA sign-in OK")
finally:
    driver.quit()
    server.shutdown()
