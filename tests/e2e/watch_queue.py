"""End-to-end check that the queue really watches: add a drop, start the queue, Chrome opens the
stream and watch time goes up.

Runs the real backend, worker and Chrome (in the Docker image in CI) against a local stand-in for
a Kick stream page, with its own data folder. Kick itself is not asked whether the channel is live:
the test channel always is. Usage: python tests/e2e/watch_queue.py
"""
import http.server
import json
import os
import shutil
import sys
import tempfile
import threading
import time

DATA_DIR = tempfile.mkdtemp(prefix="kdm-e2e-")
os.environ["KDM_DATA_DIR"] = DATA_DIR  # before the app is imported: it picks its folders on import

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

import core.api  # noqa: E402
from core import winui_service  # noqa: E402
from utils.helpers import cookie_file_for_account, domain_from_url  # noqa: E402

WATCH_SECONDS = 20  # watch time that must be counted
TIMEOUT = 150

page = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "fake_stream.html"), "rb").read()


class StreamPage(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(page)))
        self.end_headers()
        self.wfile.write(page)

    def log_message(self, *args):
        pass


server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), StreamPage)
threading.Thread(target=server.serve_forever, daemon=True).start()
url = f"http://127.0.0.1:{server.server_address[1]}/fakestreamer"


# The test channel is always live; everything else is unknown (never asks Kick).
def live_status(check_url, use_cache=True):
    return True if str(check_url).startswith(url) else None


core.api.kick_live_status_by_api = live_status
for module in list(sys.modules.values()):
    if getattr(module, "__name__", "").startswith("core.service") and hasattr(module, "kick_live_status_by_api"):
        module.kick_live_status_by_api = live_status

logs = []


def emit(event):
    if event.get("type") == "log":
        record = event.get("log") or {}
        line = f"[{record.get('drop', '')}] {record.get('message', '')}"
        logs.append(line)
        print("log:", line, flush=True)


backend = winui_service.WinUIBackend(emit)
backend.config.accounts = [{"id": "e2e", "name": "E2E"}]
backend.config.default_account_id = "e2e"
backend.config.auto_start = False
backend.config.farm_reward_cases = False
backend.config.auto_claim_rewards = False
backend.config.save()
# A saved login for the test page's address, as after a sign-in.
cookie_path = cookie_file_for_account(domain_from_url(url), "e2e")
os.makedirs(os.path.dirname(cookie_path), exist_ok=True)
with open(cookie_path, "w", encoding="utf-8") as f:
    json.dump([], f)

failed = None
try:
    result = backend.add_manual({"url": url, "minutes": 30, "account_id": "e2e"})
    assert result.get("ok"), result
    item_id = backend.config.items[-1]["id"]
    print("added", item_id, url, flush=True)
    backend.start_queue()

    deadline = time.time() + TIMEOUT
    watched = 0
    status = ""
    while time.time() < deadline:
        state = backend.state()
        item = next((i for i in state["items"] if i["id"] == item_id), {})
        status = item.get("status", "")
        worker = backend.workers.get(item_id)
        watched = getattr(worker, "elapsed_seconds", 0) if worker else 0
        stopped = next((line for line in logs if "Player stopped" in line), None)
        if stopped:
            raise AssertionError(stopped.splitlines()[0])
        if watched >= WATCH_SECONDS:
            break
        time.sleep(2)
    print(f"status={status!r} watched={watched}s", flush=True)
    assert any("Chrome is open" in line for line in logs), "Chrome never opened the stream"
    assert status == "Watching", f"expected Watching, got {status!r}"
    assert watched >= WATCH_SECONDS, f"watch time did not go up: {watched}s after {TIMEOUT}s"
    print("Queue watch OK", flush=True)
except BaseException as error:  # noqa: BLE001 - report, then fail below
    failed = error
finally:
    try:
        backend.stop_queue()
    except Exception:
        pass
    deadline = time.time() + 20
    while backend.workers and time.time() < deadline:
        time.sleep(0.5)
    server.shutdown()

if failed:
    print("FAILED:", failed, flush=True)
    print("\n".join(logs[-40:]), flush=True)
shutil.rmtree(DATA_DIR, ignore_errors=True)
# The backend's own background threads need not be waited for.
os._exit(1 if failed else 0)
