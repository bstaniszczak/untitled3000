"""A plugin's web page in a window: :class:`WebPage` (docs/dev/webviews.md).

One ``WebPage`` is one ``wx.html2.WebView`` showing a page of a plugin's ``web/`` folder
(``assets.AssetSite``) with the bridge ``u3k.js``. It knows nothing about panes, dialogs or
tabs — the plugin surfaces (``ui/plugins/web.py``: panes, dialogs; later editor tabs) put
it where it belongs and get the page's messages through ``on_event``.

* The web view is created by :meth:`ensure_built` (first show, ≈ 0.4 s for the first one in
  the process), never in ``__init__``. Without a web view engine the panel shows
  ``missing_webview_text`` and every call still works (messages are dropped; the owner logs
  that once).
* Host → page: :meth:`send` (``u3k._receive``), :meth:`apply_theme` (``u3k._theme``) run as
  scripts once the page said ``ready`` (queued before, dropped by :meth:`reload`).
* Page → host: validated by ``core.webview.parse_page_message``; ``ready``, ``key`` and
  ``focus`` are handled here, everything else goes to ``on_event``.
* Navigation stays on the plugin's origin. A web link (``http(s)`` / ``mailto``) the user
  clicks opens in the system browser (the bridge turns the click into a new window, which
  carries the gesture); navigation or ``window.open`` from script without a click, and any
  other scheme, are refused.
* ``key`` messages count only while the page has the keyboard (Windows; elsewhere the
  window's key hook sees the keys) — a page in the background cannot type shortcuts.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

import wx

from untitled3000.core import webview as rules
from untitled3000.ui import webview as shared
from untitled3000.ui.external import open_external
from untitled3000.ui.webview.assets import AssetSite, make_handler

if TYPE_CHECKING:
    from untitled3000.ui.main_frame import MainFrame

log = logging.getLogger(__name__)

EXTERNAL = ("http://", "https://", "mailto:")
MAX_QUEUED = 1000  # calls kept for a page that has not loaded yet (the newest win)
MAX_QUEUED_BYTES = 8 * 1024 * 1024  # ... and at most this much script text in total


class WebPage(wx.Panel):
    def __init__(
        self,
        parent: wx.Window,
        *,
        root: Path,
        entry: str,
        label: str,
        boot: Callable[[], dict[str, Any]],
        on_event: Callable[[rules.PageMessage], None],
        wasm: bool = False,
        what: str = "This view",
        dev_tools: bool = False,
        key_frame: Callable[[], MainFrame | None] | None = None,
    ) -> None:
        """``root``: the plugin's ``web/`` folder; ``entry``: the page's path inside it;
        ``label``: the host label (``core.webview.host_label``); ``boot()``: the bridge's
        start data (``data``, ``state``, ``theme``, ``dialog``) — the key settings are added
        here; ``key_frame()``: the window whose shortcuts a focused page hands back to (None:
        keys stay in the page — dialogs)."""
        super().__init__(parent)
        self.site = AssetSite(root, label=label, wasm=wasm, boot=self._boot)
        self.entry = entry
        self._boot_data = boot
        self.on_event = on_event
        self.what = what
        self.dev_tools = dev_tools
        self.key_frame = key_frame
        self.web: Any = None
        self.built = False
        self.ready = False
        self.page_focused = False
        self.loads = 0  # pages loaded (tests)
        self._queue: list[str] = []
        self._queued_bytes = 0
        self._dropped = False
        self._handler: Any = None
        self._sizer = wx.BoxSizer(wx.VERTICAL)
        self.SetSizer(self._sizer)

    # -- building --------------------------------------------------------------------------
    def ensure_built(self) -> bool:
        """Create the web view and load the page. False without a web view engine."""
        if self.built:
            return self.web is not None
        self.built = True
        if not shared.webview_available():
            label = wx.StaticText(self, label=shared.missing_webview_text(self.what))
            self._sizer.Add(label, 1, wx.EXPAND | wx.ALL, 12)
            self.Layout()
            return False
        import wx.html2 as html2

        from untitled3000.platform import webview as native

        web = html2.WebView.New(shared.webview_backend())  # two-step: the handler first
        self._handler = make_handler(self.site)
        web.RegisterHandler(self._handler)
        if not web.Create(self):
            log.warning("could not create a web view for %s", self.site.label)
            self._sizer.Add(wx.StaticText(self, label=f"{self.what} could not start."), 1)
            self.Layout()
            return False
        web.EnableContextMenu(self.dev_tools)
        web.EnableAccessToDevTools(self.dev_tools)
        if hasattr(web, "EnableBrowserAcceleratorKeys"):
            web.EnableBrowserAcceleratorKeys(False)  # F5 / Ctrl+F / Ctrl+P belong to us
        shared.add_script_handler(self, web, self._on_message)
        self.Bind(wx.EVT_WINDOW_DESTROY, self._on_destroy)
        web.Bind(html2.EVT_WEBVIEW_NAVIGATING, self._on_navigating)
        web.Bind(html2.EVT_WEBVIEW_NEWWINDOW, self._on_new_window)
        if self.key_frame is not None:
            # Linux / macOS: the window's key hook sees the page's keys first
            web.owns_key = rules.page_owns_key  # pyright: ignore[reportAttributeAccessIssue]
        native.register_secure_scheme(web.GetNativeBackend(), self.site.scheme)
        self._sizer.Add(web, 1, wx.EXPAND)
        self.web = web
        self.Layout()
        self._load()
        return True

    def _on_destroy(self, evt: wx.WindowDestroyEvent) -> None:
        evt.Skip()
        if evt.GetEventObject() is self and self.web:
            # macOS: the engine may still ask the scheme handler wx deletes with the view
            shared.retire_web_view(self.web)

    def _load(self) -> None:
        self.ready = False
        if self.loads:  # a reload drops what waited for the old page; the first load keeps
            self._queue.clear()
            self._queued_bytes = 0  # what was posted before the web view existed
        self.loads += 1
        self.web.LoadURL(f"{self.site.url(self.entry)}?load={self.loads}")  # never a cached page

    def _boot(self) -> dict[str, Any]:
        data = dict(self._boot_data())
        frame = self.key_frame() if self.key_frame is not None else None
        if frame is not None:
            from untitled3000.ui.webview.keys import editor_keys_for

            data["editorKeys"] = editor_keys_for(frame.app)
            data["forwardKeys"] = wx.Platform == "__WXMSW__"
        else:
            data["editorKeys"] = []
            data["forwardKeys"] = False
        return data

    # -- host → page ------------------------------------------------------------------------
    def send(self, json_text: str) -> bool:
        """Deliver one message (JSON text) to the page's ``u3k.onMessage`` handlers. False:
        no web view (the message is dropped)."""
        return self._call("_receive", json_text)

    def apply_theme(self, theme_json: str) -> None:
        self._call("_theme", theme_json)

    def _call(self, fn: str, json_text: str) -> bool:
        if self.built and self.web is None:
            return False
        script = f"window.u3k && u3k.{fn}({json_text});"
        if not self.ready:
            size = len(script)
            # a page never shown: keep the newest, within a count and a byte budget
            while self._queue and (
                len(self._queue) >= MAX_QUEUED or self._queued_bytes + size > MAX_QUEUED_BYTES
            ):
                if not self._dropped:
                    log.warning("%s: page not loaded, older messages dropped", self.site.label)
                    self._dropped = True
                self._queued_bytes -= len(self._queue.pop(0))
            if size > MAX_QUEUED_BYTES:  # one message over the whole budget: refuse it
                if not self._dropped:
                    log.warning("%s: page not loaded, message too large dropped", self.site.label)
                    self._dropped = True
                return True
            self._queue.append(script)
            self._queued_bytes += size
            return True
        shared.run_script(self.web, script)
        return True

    def reload(self) -> None:
        """Load the page again (its boot data — state, theme — is read anew)."""
        if self.web is not None:
            self._load()

    def focus_page(self) -> None:
        if self.web is not None:
            self.web.SetFocus()

    def has_focus(self, focus: wx.Window | None) -> bool:
        web = self.web
        if web is None:
            return False
        return focus is web or (focus is None and self.page_focused and self.IsShownOnScreen())

    # -- page → host ------------------------------------------------------------------------
    def _on_message(self, evt: Any) -> None:
        try:
            msg = rules.parse_page_message(evt.GetString())
        except rules.WebMessageError as e:
            log.warning("%s: message from the page refused (%s)", self.site.label, e.code)
            return
        if msg.type == "ready":
            self.ready = True
            queued, self._queue = self._queue, []
            self._queued_bytes = 0
            for script in queued:
                shared.run_script(self.web, script)
        elif msg.type == "key":
            frame = self.key_frame() if self.key_frame is not None else None
            # only a page that has the keyboard (Windows forwards keys; elsewhere the key
            # hook sees them): a page in the background must not type editor shortcuts
            if not self._may_forward_keys():
                log.info("%s: key message without focus refused", self.site.label)
                return
            if frame is not None:
                from untitled3000.ui.webview.keys import page_key

                page_key(frame, msg.key, self._capture)
            return
        elif msg.type == "focus":
            self.page_focused = bool(msg.data)
        self.on_event(msg)

    def _may_forward_keys(self) -> bool:
        return wx.Platform == "__WXMSW__" and self.has_focus(_focused_window())

    def _capture(self, on: bool) -> None:
        if self.web is not None:
            shared.run_script(self.web, f"window.u3k && u3k._capture({'true' if on else 'false'});")

    def _on_navigating(self, evt: Any) -> None:
        url = str(evt.GetURL())
        if self.site.owns_url(url):
            return
        evt.Veto()  # leaving the plugin's origin in place: script, never a click (the
        # bridge opens clicked web links as new windows, which carry the user's gesture)
        if url and not url.startswith(("about:", "data:", "blob:")):
            log.info("%s: navigation away refused: %s", self.site.label, url)

    def _on_new_window(self, evt: Any) -> None:
        import wx.html2 as html2

        url = str(evt.GetURL())
        evt.Veto()
        user = evt.GetNavigationAction() == html2.WEBVIEW_NAV_ACTION_USER
        _open_external(url, user=user, label=self.site.label)


def _focused_window() -> wx.Window | None:
    """``wx.Window.FindFocus()`` (tests replace this)."""
    return wx.Window.FindFocus()


def _open_external(url: str, *, user: bool, label: str = "") -> bool:
    """A link the page opens: to the browser only when the user clicked it and it is
    ``http(s)`` / ``mailto``. Script (a timer, ``window.open`` on load) opens nothing."""
    if not user:
        log.info("%s: window.open without a click refused: %s", label, url)
        return False
    if url.startswith(EXTERNAL):
        return open_external(url)
    if url and not url.startswith(("about:", "data:", "blob:")):
        log.info("%s: link refused: %s", label, url)
    return False
