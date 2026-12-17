"""Loopback-only dashboard for one trusted user, optionally behind a private proxy."""
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import threading
import time

import monitor
from scheduler import transaction, change, ACTIVE

WEB = Path(__file__).parent / "web"
FILES = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"),
         "/style.css": ("style.css", "text/css"), "/mark.svg": ("mark.svg", "image/svg+xml")}


class Samples:
    def __init__(self, home):
        self.home = home
        self.last = {}
        self.history = deque(maxlen=60)
        self.guard = threading.Lock()

    def get(self, jobs):
        if time.time() - self.last.get("at", 0) > 4 and self.guard.acquire(False):
            threading.Thread(target=self.refresh, args=(jobs,), daemon=True).start()
        return self.last

    def refresh(self, jobs):
        try:
            metrics = monitor.hardware(self.home)
            self.history.append([metrics["cpu"], metrics["gpu"], metrics["ram"], metrics["swap"]])
            self.last = {**metrics, **monitor.processes(jobs), "history": list(self.history),
                         "blockers": [] if jobs else monitor.blockers(self.home), "at": time.time()}
        finally:
            self.guard.release()


def server(home, port, proxy=""):
    samples = Samples(home)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def origin(self):
            host = self.headers.get("Host")
            if host in {f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"}:
                return "http://" + host
            if proxy and host == proxy and self.headers.get("X-Forwarded-Host") == proxy:
                return "https://" + proxy
            return None

        def answer(self, code, value, mime="application/json"):
            body = value if isinstance(value, bytes) else json.dumps(value).encode()
            self.send_response(code)
            self.send_header("Content-Type", mime + "; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if not self.origin():
                return self.answer(403, {})
            if self.path in FILES:
                filename, mime = FILES[self.path]
                return self.answer(200, (WEB/filename).read_bytes(), mime)
            if self.path not in ("/health", "/api"):
                return self.answer(404, {})
            with transaction(home) as state:
                if self.path == "/health":
                    return self.answer(200, {"ok": True})
                jobs = [j for j in state["jobs"] if j["status"] in ACTIVE]
            self.answer(200, {**state, "metrics": samples.get(jobs), "now": time.time()})

        def do_POST(self):
            if (self.path != "/control" or not self.origin() or self.headers.get("Origin") != self.origin()
                    or self.headers.get("X-Queue-Control") != "1"
                    or self.headers.get("Content-Type") != "application/json"):
                return self.answer(403, {})
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 1 <= length <= 512:
                    raise ValueError
                msg = json.loads(self.rfile.read(length))
                if not isinstance(msg, dict) or not all(isinstance(x, str) for x in msg.values()):
                    raise ValueError
                change(home, msg["action"], msg.get("id", ""))
            except (ValueError, KeyError):
                return self.answer(400, {"error": "Invalid request or job changed"})
            self.answer(200, {"ok": True})

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def serve(home):
    config = Path(__file__).with_name("proxy.local")
    proxy = config.read_text().strip() if config.exists() else ""
    httpd = server(home, int(os.environ.get("PORT", "8976")), proxy)
    print(f"Serving on http://127.0.0.1:{httpd.server_port}", flush=True)
    httpd.serve_forever()
