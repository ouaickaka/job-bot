"""A local server for the apply-route fixtures: stdlib only, bound to 127.0.0.1 on a free port, never the internet.

The fixture forms post to /submitted/<route>. That is the only way they send anything, and the server counts those posts, so
a count of zero after a dry run is evidence that nothing was submitted.
"""

from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "forms"

# Path prefix -> fixture file. A prefix also serves the sub-paths a route opens (/ashby/<id>/application, and so on).
PAGES = {
    "/ashby": "ashby.html",
    "/greenhouse": "greenhouse.html",
    "/lever": "lever.html",
    "/jobs/view/": "linkedin_modal.html",
    "/reed": "reed.html",
    "/workable": "workable.html",
    "/smartrecruiters": "smartrecruiters.html",
}

# Pages written inline: a company careers page that embeds a Greenhouse form, and a LinkedIn feed (the sign-in landing page).
INLINE = {
    "/careers": (
        '<!doctype html><html lang="en-GB"><body><h1>Careers at Acme</h1>'
        '<iframe id="grnhse_iframe" title="Greenhouse job form" src="/greenhouse" width="900" height="1200"></iframe>'
        "</body></html>"
    ),
    "/feed/": "<!doctype html><html lang='en-GB'><body><h1>Feed</h1></body></html>",
}

THANKS = b"<!doctype html><html lang='en-GB'><body><h1>Thanks for applying</h1><p>Your application has been received.</p></body></html>"


class FormServer:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._posts: dict[str, int] = {}
        handler = type("FixtureHandler", (_Handler,), {"owner": self})
        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self._httpd.server_address[1]}"

    def url(self, path: str) -> str:
        return self.base + path

    def start(self) -> FormServer:
        self._thread.start()
        return self

    def close(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()

    def submits(self, route: str) -> int:
        """How many times a fixture form for this route was posted (the submit button was really clicked)."""
        with self._lock:
            return self._posts.get(route, 0)

    def reset(self) -> None:
        with self._lock:
            self._posts.clear()

    def _page(self, path: str) -> bytes | None:
        if path in INLINE:
            return INLINE[path].encode()
        for prefix, name in PAGES.items():
            if path.startswith(prefix):
                return (FIXTURES / name).read_bytes()
        return None

    def _posted(self, route: str) -> None:
        with self._lock:
            self._posts[route] = self._posts.get(route, 0) + 1


class _Handler(BaseHTTPRequestHandler):
    owner: FormServer  # set on the subclass by FormServer

    def do_GET(self) -> None:
        body = self.owner._page(urlparse(self.path).path)
        if body is None:
            self.send_error(404)
            return
        self._send(body)

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        length = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(length)
        if not path.startswith("/submitted/"):
            self.send_error(404)
            return
        self.owner._posted(path.rsplit("/", 1)[-1])
        self._send(THANKS)

    def _send(self, body: bytes) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:  # the tests read the counts, not the log
        return
