"""Serve one local build and open the browser only once its listener is ready."""
import json
import os
from pathlib import Path
import re
import socket
import sys
import tempfile
import threading
import time
import webbrowser
from urllib.request import ProxyHandler, Request, build_opener

import uvicorn

# Embeddable CPython uses an isolated search path.
sys.path.insert(0, str(Path(__file__).resolve().parent))


def check_app(url):
    browser = build_opener(ProxyHandler({}))

    def fetch(path, body=None):
        data = json.dumps(body).encode() if body else None
        req = Request(url + path, data=data, headers={"Origin": url, "Content-Type": "application/json"})
        with browser.open(req, timeout=45) as response:
            return response.read()

    html = fetch("/").decode()
    asset = re.search(r'<script [^>]*src="(/assets/[^"]+\.js)"', html)
    if not asset or b"Running total (the motivating example)" not in fetch(asset[1]):
        raise RuntimeError("The built editor or its examples are missing.")
    health = json.loads(fetch("/api/health"))
    menu = json.loads(fetch("/api/examples"))
    code = next(row["code"] for row in menu if row["id"] == "running_total")
    body = {"language": "python", "code": code}
    run = json.loads(fetch("/api/run", body))
    if health["status"] != "ok" or run["stdout"].strip() != "13" or not run["steps"]:
        raise RuntimeError("The Python trace check failed.")
    if not json.loads(fetch("/api/sheet", body))["ok"]:
        raise RuntimeError("Could not build a study sheet.")
    print(f"CodeLens {health['version']} passed. {len(menu)} examples, Python output 13, "
          f"{len(run['steps'])} steps and a study sheet.")


def serve(check):
    from app.main import app

    with socket.socket() as listener:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            listener.bind(("127.0.0.1", 0 if check else 8000))
        except OSError:
            listener.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{listener.getsockname()[1]}"
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", access_log=False))
        passed = threading.Event()

        def ready():
            deadline = time.monotonic() + 45
            try:
                while not server.started:
                    if time.monotonic() > deadline:
                        raise TimeoutError("CodeLens did not start in time.")
                    time.sleep(0.1)
                if check:
                    check_app(url)
                    passed.set()
                else:
                    print(f"\nCodeLens is ready. Open {url}\nKeep this window open. Press Ctrl+C to stop.", flush=True)
                    if os.environ.get("CODELENS_NO_BROWSER") != "1":
                        webbrowser.open(url)
            finally:
                if check:
                    server.should_exit = True

        opener = threading.Thread(target=ready, daemon=True)
        opener.start()
        try:
            server.run(sockets=[listener])
        except KeyboardInterrupt:
            return 1 if check else 0
        if check:
            opener.join(timeout=2)
            return 0 if passed.is_set() else 1
        return 0


if __name__ == "__main__":
    if "--check" in sys.argv:
        with tempfile.TemporaryDirectory() as directory:
            os.environ["CODELENS_DATA_DIR"] = directory
            sys.exit(serve(True))
    sys.exit(serve(False))
