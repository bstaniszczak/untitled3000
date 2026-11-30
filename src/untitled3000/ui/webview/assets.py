"""Serving a plugin's ``web/`` folder to a web view (docs/dev/webviews.md, "Assets").

WebView2 refuses ES modules from ``file://`` pages, so plugin pages come from a custom URL
scheme served by a ``wx.html2.WebViewHandler`` (spike ``spikes/s09_web_assets.py``):

* **WebView2**: the handler's virtual host — ``https://<plugin>.u3k/<path>`` (a secure,
  ordinary https origin; the handler receives ``u3k:<path>``);
* **WKWebView**: ``u3k://<plugin>/<path>`` (``WKURLSchemeHandler``; the handler must exist
  before the web view is created — hence the two-step ``WebView.New(backend)`` /
  ``RegisterHandler`` / ``Create``);
* **WebKitGTK**: ``u3k<n>://<plugin>/<path>`` — a scheme per web view: wx registers the
  handler on the shared ``WebKitWebContext`` with the registering view as its data, so one
  scheme shared by several views would answer through the newest (or a destroyed) one.
  The scheme is also marked secure and CORS-enabled (``platform.webview``).

:class:`AssetHandler` answers with the file's bytes and content type
(``core.webview.mime_type``), only for paths inside the root (``asset_path`` plus a check
of the resolved path: no symlink leaves it either). HTML pages get the CSP and the bridge
script injected at the top of ``<head>``; ``/__u3k/u3k.js`` is the bridge itself (the
static ``data/webview/u3k.js`` after the page's boot data). Reads are synchronous — the
engines call the handler on the GUI thread — which is fine for a plugin's own small files;
a large file (a wasm module of a few MB) costs a few milliseconds once per load.
"""

from __future__ import annotations

import io
import itertools
import logging
from collections.abc import Callable
from functools import cache
from pathlib import Path
from typing import Any

import wx

from untitled3000.core import webview as rules

log = logging.getLogger(__name__)

BRIDGE_PATH = f"{rules.RESERVED}/u3k.js"
_gtk_schemes = itertools.count(1)


def engine() -> rules.Engine:
    return "edge" if wx.Platform == "__WXMSW__" else "webkit"


def new_scheme() -> str:
    """The scheme for a new web view: ``u3k``, a fresh ``u3k<n>`` on WebKitGTK."""
    if wx.Platform == "__WXGTK__":
        return f"{rules.SCHEME}{next(_gtk_schemes)}"
    return rules.SCHEME


@cache
def bridge_source() -> str:
    """``data/webview/u3k.js`` (read once)."""
    from untitled3000.core.paths import package_data_dir

    return (package_data_dir() / "webview" / "u3k.js").read_text(encoding="utf-8")


def _html_handler_base() -> type:
    import wx.html2 as html2

    return html2.WebViewHandler


class AssetSite:
    """What one page serves: ``root`` (the plugin's ``web/`` folder), its origin and CSP,
    and ``boot()`` → the data the bridge starts with (``window.__u3kBoot``)."""

    def __init__(
        self,
        root: Path,
        *,
        label: str,
        wasm: bool,
        boot: Callable[[], dict[str, Any]],
    ) -> None:
        self.root = root
        self.label = label
        self.scheme = new_scheme()
        self.engine: rules.Engine = engine()
        self.origin = rules.page_origin(self.engine, self.scheme, label)
        self.csp = rules.build_csp(self.origin, wasm=wasm)
        self.boot = boot
        self.served = 0  # files answered (tests)
        self.pages = 0  # HTML pages served: a fresh bridge URL each time (no cached boot)

    def url(self, path: str) -> str:
        return rules.page_url(self.engine, self.scheme, self.label, path)

    def owns_url(self, url: str) -> bool:
        return url.startswith(self.origin + "/") or url == self.origin

    def respond(self, uri: str) -> tuple[bytes, str] | None:
        """The bytes and content type for ``uri``, or None (not found / not allowed)."""
        rel = rules.asset_path(rules.uri_path(uri))
        if rel is None:
            return None
        if rel == BRIDGE_PATH:
            boot = rules.encode_json(self.boot(), max_bytes=rules.MAX_POST_BYTES, what="boot")
            text = f"window.__u3kBoot = {boot};\n{bridge_source()}"
            return text.encode("utf-8"), rules.mime_type(rel)
        if rel.split("/", 1)[0] == rules.RESERVED:
            return None
        root = self.root.resolve()
        target = (root / rel).resolve()
        if not target.is_relative_to(root) or not target.is_file():
            return None
        data = target.read_bytes()
        mime = rules.mime_type(rel)
        if mime.startswith("text/html"):
            html = data.decode("utf-8", errors="replace")
            # the bridge carries the boot data (state, theme): WebKitGTK caches a script
            # of the same URL across reloads, so every page gets its own query
            self.pages += 1
            snippet = rules.head_snippet(self.csp, f"/{BRIDGE_PATH}?p={self.pages}")
            data = rules.inject_head(html, snippet).encode("utf-8")
        return data, mime


def make_handler(site: AssetSite) -> Any:
    """A ``wx.html2.WebViewHandler`` for ``site`` (register it before ``WebView.Create``)."""
    base = _html_handler_base()

    class AssetHandler(base):  # type: ignore[misc, valid-type]
        def GetFile(self, uri: str) -> Any:  # wx override
            try:
                got = site.respond(uri)
            except Exception:  # never let an exception reach the engine
                log.exception("serving %s failed", uri)
                return None
            if got is None:
                log.debug("web page asset refused / missing: %s", uri)
                return None
            data, mime = got
            site.served += 1
            stream: Any = io.BytesIO(data)  # wxPython takes a file-like object
            return wx.FSFile(stream, uri, mime, "", wx.DateTime.Now())

    handler = AssetHandler(site.scheme)
    if site.engine == "edge":
        handler.SetVirtualHost(f"{site.label}.{rules.SCHEME}")
    return handler
