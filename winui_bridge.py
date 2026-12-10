"""JSON-lines bridge between WinUI and the Python automation backend."""
from __future__ import annotations

import json
import os
import site
import sys
import threading
from concurrent.futures import ThreadPoolExecutor

sys.dont_write_bytecode = True

APP_DIR = os.path.dirname(os.path.abspath(__file__))
PYTHON_LIBS_DIR = os.path.join(APP_DIR, "python_libs")
if os.path.isdir(PYTHON_LIBS_DIR):
    site.addsitedir(PYTHON_LIBS_DIR)
    if PYTHON_LIBS_DIR not in sys.path:
        sys.path.insert(0, PYTHON_LIBS_DIR)

from core.winui_service import WinUIBackend

_write_lock = threading.Lock()
_protocol_out = sys.stdout


def write_message(message):
    with _write_lock:
        _protocol_out.write(json.dumps(message, separators=(",", ":")) + "\n")
        _protocol_out.flush()


def _handle_request(backend, request):
    request_id = request.get("id")
    try:
        result = backend.handle(request.get("command"), request.get("payload") or {})
        write_message({"id": request_id, "result": result})
    except Exception as exc:
        write_message({"id": request_id, "error": str(exc)})


def run_daemon():
    sys.stdout = sys.stderr
    backend = WinUIBackend(lambda event: write_message({"event": event}))
    # Commands run in parallel so a slow one (drop fetch, login, progress sync)
    # never blocks Stop or Skip.
    pool = ThreadPoolExecutor(max_workers=6, thread_name_prefix="bridge")
    write_message({"ready": True})
    try:
        for line in sys.stdin:
            if not line.strip():
                continue
            try:
                request = json.loads(line)
            except Exception as exc:
                write_message({"id": None, "error": f"Invalid request: {exc}"})
                continue
            if not isinstance(request, dict):
                continue
            if request.get("command") == "shutdown":
                _handle_request(backend, request)
                break
            pool.submit(_handle_request, backend, request)
    finally:
        # stdin closes when the app exits or crashes: save progress and close Chrome.
        try:
            backend.shutdown()
        except Exception as exc:
            print(f"Shutdown error: {exc}")
        pool.shutdown(wait=False, cancel_futures=True)


def run_oneshot():
    sys.stdout = sys.stderr
    backend = WinUIBackend(lambda _event: None)
    request = json.loads(sys.stdin.readline() or "{}")
    result = backend.handle(request.get("command"), request.get("payload") or {})
    write_message(result)


if __name__ == "__main__":
    if "--daemon" in sys.argv:
        run_daemon()
    else:
        run_oneshot()
