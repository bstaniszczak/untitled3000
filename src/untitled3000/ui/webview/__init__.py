"""What every web surface of the editor shares (docs/dev/webviews.md).

The Markdown preview (``ui/preview.py``), the terminal (``ui/terminal/view.py``) and the
plugins' pages (:mod:`.page`: panes, dialogs, later editor tabs) all host a
``wx.html2.WebView``; this package holds the parts they have in common:

* :func:`webview_backend` / :func:`webview_available` / :func:`missing_webview_text` —
  WebView2 on Windows (wx's default there is the old IE engine), WebKitGTK on Linux,
  WKWebView on macOS; what to show when the runtime is missing;
* :func:`use_data_folder` — WebView2's profile in our data folder;
* :func:`add_script_handler` — the ``wx`` script message handler and its lifetime fix;
* :func:`retire_web_view` — macOS: a web view with a custom scheme handler outlives its
  window until its page is gone (see there);
* :func:`run_script` — fire-and-forget JavaScript without wx's ``eval()`` wrapper on Linux /
  macOS (``platform/webview.py``), so pages keep a CSP without ``'unsafe-eval'``;
* :mod:`.keys` — editor shortcuts pressed inside a page (keyboard hand-back);
* :mod:`.assets` — serving a plugin's ``web/`` folder through a custom URL scheme;
* :mod:`.page` — :class:`~.page.WebPage`, a plugin page with the ``u3k.js`` bridge.

Nothing here creates a web view at import time; ``wx.html2`` is imported on first use.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import wx

PARK_GRACE_MS = 200  # a retired web view lives this long after ``about:blank`` has loaded
PARK_LIMIT_MS = 5000  # … and at most this long when that load never reports back
_parking: wx.Frame | None = None  # hidden owner of the retired web views (macOS)
_parked: dict[Any, Any] = {}  # retired web view → its finish() (tests may call it)


def webview_backend() -> Any:
    """The WebView engine: WebView2 (Edge) on Windows — wx's default there is the old IE
    engine — and the platform default elsewhere (WebKitGTK on Linux, WKWebView on macOS)."""
    import wx.html2 as html2

    if wx.Platform == "__WXMSW__":
        return html2.WebViewBackendEdge
    return html2.WebViewBackendDefault


def webview_available() -> bool:
    try:  # Linux: wx's webview library fails to load when WebKitGTK is not installed
        import wx.html2 as html2
    except ImportError:
        return False
    return bool(html2.WebView.IsBackendAvailable(webview_backend()))


def missing_webview_text(what: str = "The preview") -> str:
    """Shown in place of a web view when the engine is missing (``what`` needs …)."""
    if wx.Platform == "__WXMSW__":
        return f"{what} needs the Microsoft Edge WebView2 runtime."
    if wx.Platform == "__WXGTK__":
        return f"{what} needs WebKitGTK (Ubuntu: the libwebkit2gtk-4.1-0 package)."
    return f"{what} needs a web view, which is not available here."


def use_data_folder(folder: Path) -> None:
    """Keep WebView2's profile (cache, cookies) in our data dir instead of
    ``%LOCALAPPDATA%\\<exe name>``; read once per process when the first WebView starts."""
    os.environ["WEBVIEW2_USER_DATA_FOLDER"] = str(folder)


def add_script_handler(owner: wx.Window, web: Any, handler: Any) -> None:
    """Register the ``wx`` script message handler and drop it again when ``owner`` is destroyed.

    wxWebViewWebKit's native handler keeps a raw pointer to the C++ web view; a message from
    the page that arrives after the view is gone (macOS: during the next event pump) crashes
    in ``-[WebViewScriptMessageHandler userContentController:didReceiveScriptMessage:]``.
    Removing the handler while the view is still alive closes that window."""
    import wx.html2 as html2

    web.AddScriptMessageHandler("wx")  # before LoadURL, or 'ready' is lost
    web.Bind(html2.EVT_WEBVIEW_SCRIPT_MESSAGE_RECEIVED, handler)

    def release(evt: wx.WindowDestroyEvent) -> None:
        evt.Skip()
        if evt.GetEventObject() is not owner:
            return
        try:
            web.Unbind(html2.EVT_WEBVIEW_SCRIPT_MESSAGE_RECEIVED)
            web.RemoveScriptMessageHandler("wx")
        except RuntimeError:  # the C++ view is already gone
            pass

    owner.Bind(wx.EVT_WINDOW_DESTROY, release)


def retire_web_view(web: Any) -> bool:
    """macOS: take ``web`` — whose window is being destroyed — out of it and destroy it only
    once its page is gone. False elsewhere (nothing to do: destroy it with its window).

    WKWebView outlives wx's window: the page keeps running, and a request to a custom scheme
    (a plugin page's ``u3k://`` assets, also one queued by a ``LoadURL`` just before the
    destroy) reaches wx's ``WebViewCustomProtocol`` through a raw pointer to the
    ``wxWebViewHandler`` — which wx deleted with the window: a crash on a later event pump.
    So the web view moves to a hidden parking frame, loads ``about:blank`` (the plugin's
    document and its requests end) and is destroyed :data:`PARK_GRACE_MS` after that load;
    the parking frame goes when it is empty, so it never keeps the app from exiting for
    long. Call it from the owner's ``EVT_WINDOW_DESTROY`` (children are still alive).

    Whether a parked view still exists comes from its own ``EVT_WINDOW_DESTROY``, never
    from ``bool(web)``: a ``WebView.New`` object is not sip's subclass, so its wrapper still
    looks alive when wx deleted it with its parent (the parking frame went while views
    waited in it: all windows closed). And a parking frame on its way out (top-level
    deletion is deferred to idle time) is forgotten at once, never reused."""
    global _parking
    if wx.Platform != "__WXMAC__":
        return False
    import wx.html2 as html2

    try:
        if _parking is None:
            _parking = wx.Frame(None, title="", style=0)
            _parking.Bind(wx.EVT_WINDOW_DESTROY, _parking_gone)
        for kind in (
            html2.EVT_WEBVIEW_NAVIGATING,
            html2.EVT_WEBVIEW_NEWWINDOW,
            html2.EVT_WEBVIEW_SCRIPT_MESSAGE_RECEIVED,
            html2.EVT_WEBVIEW_LOADED,
        ):
            web.Unbind(kind)  # the page's handlers belong to the window being destroyed
        web.Reparent(_parking)
    except RuntimeError:  # the C++ view is already gone
        return False
    done = False  # destroyed (by finish() or with the parking frame)

    def gone(evt: wx.WindowDestroyEvent) -> None:
        nonlocal done
        evt.Skip()
        if not done and evt.GetEventObject() is web:
            done = True
            _parked.pop(web, None)

    def finish() -> None:
        global _parking
        if done:
            return
        web.Destroy()  # → gone()
        if not _parked and _parking is not None:
            frame, _parking = _parking, None
            frame.Destroy()

    def loaded(evt: Any) -> None:
        evt.Skip()
        if str(evt.GetURL()).startswith("about:blank"):
            # raw wx.CallLater: runs while its window is being destroyed, with no owner (macOS)
            wx.CallLater(PARK_GRACE_MS, finish)

    _parked[web] = finish
    web.Bind(wx.EVT_WINDOW_DESTROY, gone)
    web.Bind(html2.EVT_WEBVIEW_LOADED, loaded)
    web.Stop()
    web.LoadURL("about:blank")
    # raw wx.CallLater: runs while its window is being destroyed, with no owner (macOS)
    wx.CallLater(PARK_LIMIT_MS, finish)
    return True


def _parking_gone(evt: wx.WindowDestroyEvent) -> None:
    global _parking
    evt.Skip()
    if evt.GetEventObject() is _parking:
        _parking = None


def run_script(web: Any, script: str) -> None:
    """Run JavaScript in the page of ``web``, fire and forget. Linux / macOS: straight into
    the engine — wx's ``RunScriptAsync`` wraps it in ``eval()``, which a page's CSP without
    ``'unsafe-eval'`` forbids there (``platform.webview``). Never the synchronous
    ``RunScript``: inside a WebView message handler (or a nested event loop) it waits
    forever."""
    from untitled3000.platform import webview

    if web is None:
        return
    if wx.Platform == "__WXMSW__" or not webview.run_script(web.GetNativeBackend(), script):
        web.RunScriptAsync(script)
