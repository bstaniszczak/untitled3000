"""A fake GitHub releases API for the update-check tests: ``http.server`` on 127.0.0.1 in a
thread (tests never reach the real GitHub)."""

from __future__ import annotations

import contextlib
import json
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

REPO = "owner/editor"
LATEST = f"/repos/{REPO}/releases/latest"
LIST = f"/repos/{REPO}/releases?per_page=10"


def api_release(
    tag: str, *, draft: bool = False, pre: bool = False, **extra: Any
) -> dict[str, Any]:
    """A release object as the GitHub API returns it."""
    return {
        "tag_name": tag,
        "name": extra.get("name", f"Editor {tag}"),
        "body": extra.get("body", f"Notes of {tag}"),
        "html_url": f"https://github.com/{REPO}/releases/tag/{tag}",
        "draft": draft,
        "prerelease": pre,
        "published_at": "2027-01-15T10:00:00Z",
        "assets": extra.get("assets", []),
    }


@dataclass
class Route:
    status: int = 200
    body: Any = None
    raw: bytes | None = None  # sent as is (malformed JSON)
    etag: str | None = None
    delay: float = 0.0


@dataclass
class FakeGitHub:
    routes: dict[str, Route] = field(default_factory=dict)
    requests: list[dict[str, str]] = field(default_factory=list)
    base: str = ""


@contextlib.contextmanager
def serve() -> Iterator[FakeGitHub]:
    """Unknown paths answer 404 (like a missing or private repository)."""
    fake = FakeGitHub()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            fake.requests.append({"path": self.path, **dict(self.headers.items())})
            route = fake.routes.get(self.path)
            if route is None:
                self.send_response(404)
                self.end_headers()
                self.wfile.write(b'{"message": "Not Found"}')
                return
            if route.delay:
                time.sleep(route.delay)
            if route.etag and self.headers.get("If-None-Match") == route.etag:
                self.send_response(304)
                self.send_header("ETag", route.etag)
                self.end_headers()
                return
            data = route.raw if route.raw is not None else json.dumps(route.body).encode()
            self.send_response(route.status)
            self.send_header("Content-Type", "application/json")
            if route.etag:
                self.send_header("ETag", route.etag)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            with contextlib.suppress(OSError):  # the client gave up (timeout test)
                self.wfile.write(data)

        def log_message(self, format: str, *args: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    fake.base = f"http://127.0.0.1:{server.server_address[1]}"
    t = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
    t.start()
    try:
        yield fake
    finally:
        server.shutdown()
        server.server_close()
