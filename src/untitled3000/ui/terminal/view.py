"""The terminal's web view: xterm.js (``data/terminal/``) in WebView2 / WebKitGTK / WKWebView.

**One web view per window, one xterm.js instance per terminal** — of every project of the
window. A parked project's terminals keep their instance: output still goes in while the
project is hidden, and a TUI such as Claude Code is exactly as it was when the project comes
back (no replay; a resize after the return makes it repaint at the new size).

Like the Markdown preview (``ui/preview.py``) the page is loaded **once** from a ``file:``
URL with a strict CSP (local scripts only, no eval, no network) and driven with
``RunScriptAsync`` only (a synchronous ``RunScript`` deadlocks WebView2 inside a message
handler); ``AddScriptMessageHandler("wx")`` comes before ``LoadURL``. Calls made before
the page is ready are queued.

Output is **batched**: :meth:`TerminalView.write` collects text per terminal and flushes it
at most ~60 times per second as one script (at most :data:`MAX_FLUSH` characters per
terminal per flush, the rest follows on the next tick).

Messages from the page go to a :class:`ViewHost` (the terminal manager).
"""

from __future__ import annotations

import json
import logging
import time
from typing import TYPE_CHECKING, Any, Protocol

import wx

from untitled3000.core.async_bridge import Cancellable
from untitled3000.core.textops import take_chunks
from untitled3000.ui.external import open_external

if TYPE_CHECKING:
    from untitled3000.core.async_bridge import Dispatcher

log = logging.getLogger(__name__)

FLUSH_INTERVAL = 1 / 60  # s
MAX_FLUSH = 512 * 1024  # characters per terminal per flush
HOLD_ABOVE = 4 * 1024 * 1024  # queued characters of a terminal that stop its process
RESUME_BELOW = 1024 * 1024  # ... and the level at which it may go on (W-22)


def page_url() -> str:
    from untitled3000.core.paths import package_data_dir

    return (package_data_dir() / "terminal" / "terminal.html").resolve().as_uri()


class ViewHost(Protocol):
    def page_ready(self) -> None: ...
    def page_created(self, tid: str, cols: int, rows: int) -> None: ...
    def page_input(self, tid: str, data: str) -> None: ...
    def page_resized(self, tid: str, cols: int, rows: int) -> None: ...
    def page_title(self, tid: str, title: str) -> None: ...
    def page_key(self, key: str) -> None: ...
    def page_copy(self, text: str) -> None: ...
    def page_paste(self, tid: str, text: str | None = None) -> None: ...
    def page_menu(self, tid: str, has_selection: bool) -> None: ...
    def page_focus(self, tid: str, on: bool) -> None: ...
    def page_hold(self, tid: str, held: bool) -> None: ...
    def page_screen(self, tid: str, msg: dict[str, Any]) -> None: ...
    def page_links(self, tid: str, req: int, text: str) -> None: ...
    def page_open(self, path: str, line: int, col: int) -> None: ...


class TerminalView(wx.Panel):
    def __init__(self, parent: wx.Window, host: ViewHost, dispatcher: Dispatcher) -> None:
        super().__init__(parent)
        self.host = host
        self.dispatcher = dispatcher
        self.web: Any = None
        self.built = False
        self.ready = False
        self.page_focused = False
        self._queue: list[str] = []
        self._out: dict[str, list[str]] = {}
        self._seq: dict[str, int] = {}
        self._queued: dict[str, int] = {}  # characters waiting in _out, per terminal
        self._held: set[str] = set()  # terminals whose process is held back
        self._flush_timer: Cancellable | None = None
        self._last_flush = 0.0
        self.scripts = 0  # scripts sent (tests)
        self._sizer = wx.BoxSizer(wx.VERTICAL)
        self.SetSizer(self._sizer)

    # -- building --------------------------------------------------------------------------
    def ensure_built(self, *, dev_tools: bool = False) -> bool:
        """Create the web view (first terminal). False when no web view engine exists."""
        if self.built:
            return self.web is not None
        self.built = True
        import wx.html2 as html2

        from untitled3000.ui.webview import (
            add_script_handler,
            missing_webview_text,
            webview_available,
            webview_backend,
        )

        if not webview_available():
            text = missing_webview_text("The terminal")
            self._sizer.Add(wx.StaticText(self, label=text), 1, wx.EXPAND | wx.ALL, 12)
            self.Layout()
            return False
        web = html2.WebView.New(self, backend=webview_backend())
        web.EnableContextMenu(False)
        web.EnableAccessToDevTools(dev_tools)
        if hasattr(web, "EnableBrowserAcceleratorKeys"):
            web.EnableBrowserAcceleratorKeys(False)  # F5 / Ctrl+F / Ctrl+P belong to us
        add_script_handler(self, web, self._on_message)
        web.Bind(html2.EVT_WEBVIEW_NAVIGATING, self._on_navigating)
        web.Bind(html2.EVT_WEBVIEW_NEWWINDOW, lambda e: e.Veto())
        from untitled3000.services.terminal.keys import terminal_owns_key

        # Linux / macOS: the frame's key hook sees the page's keys first (ui/main_frame)
        web.owns_key = terminal_owns_key  # pyright: ignore[reportAttributeAccessIssue]
        self._sizer.Add(web, 1, wx.EXPAND)
        self.web = web
        self.Layout()
        web.LoadURL(page_url())
        return True

    def has_focus(self, focus: wx.Window | None) -> bool:
        web = self.web
        if web is None:
            return False
        if focus is web:
            return True
        return focus is None and self.page_focused and self.IsShownOnScreen()

    # -- calls into the page ----------------------------------------------------------------
    def call(self, fn: str, *args: Any) -> None:
        payload = ",".join(json.dumps(a, ensure_ascii=False) for a in args)
        script = f"window.U3KT && U3KT.{fn}({payload});"
        if not self.ready:
            self._queue.append(script)
            return
        self._run(script)

    def _run(self, script: str) -> None:
        from untitled3000.platform import webview

        web = self.web
        if web is None:
            return
        self.scripts += 1
        if wx.Platform == "__WXMSW__" or not webview.run_script(web.GetNativeBackend(), script):
            web.RunScriptAsync(script)

    def write(self, tid: str, data: str, seq: int) -> None:
        if not data:
            return
        self._out.setdefault(tid, []).append(data)
        self._seq[tid] = seq
        n = self._queued[tid] = self._queued.get(tid, 0) + len(data)
        if n > HOLD_ABOVE and tid not in self._held:
            self._held.add(tid)
            self.host.page_hold(tid, True)
        self._schedule_flush()

    def drop(self, tid: str) -> None:
        self._out.pop(tid, None)
        self._seq.pop(tid, None)
        self._queued.pop(tid, None)
        self._held.discard(tid)

    def _schedule_flush(self) -> None:
        if self._flush_timer is not None or not self.ready:
            return
        wait = max(0.0, FLUSH_INTERVAL - (time.monotonic() - self._last_flush))
        self._flush_timer = self.dispatcher.call_later(wait, self._flush)

    def _flush(self) -> None:
        self._flush_timer = None
        if not self or not self.ready:
            return
        self._last_flush = time.monotonic()
        batch: dict[str, list[Any]] = {}
        for tid, chunks in list(self._out.items()):
            text, rest = take_chunks(chunks, MAX_FLUSH)
            if rest:
                self._out[tid] = rest
            else:
                del self._out[tid]
            batch[tid] = [text, self._seq.get(tid, 0)]
            left = self._queued[tid] = max(0, self._queued.get(tid, 0) - len(text))
            if tid in self._held and left < RESUME_BELOW:
                self._held.discard(tid)
                self.host.page_hold(tid, False)
        if batch:
            self._run(f"window.U3KT && U3KT.write({json.dumps(batch, ensure_ascii=False)});")
        if self._out:
            self._schedule_flush()

    # -- messages from the page -------------------------------------------------------------
    def _on_message(self, evt: Any) -> None:
        try:
            msg = json.loads(evt.GetString())
        except ValueError, TypeError:
            return
        if not isinstance(msg, dict):
            return
        kind = msg.get("type")
        tid = str(msg.get("id", ""))
        host = self.host
        try:
            if kind == "ready":
                self.ready = True
                queued, self._queue = self._queue, []
                for script in queued:
                    self._run(script)
                host.page_ready()
                if self._out:
                    self._schedule_flush()
            elif kind == "created":
                host.page_created(tid, int(msg.get("cols", 80)), int(msg.get("rows", 24)))
            elif kind == "data":
                host.page_input(tid, str(msg.get("d", "")))
            elif kind == "resize":
                host.page_resized(tid, int(msg.get("cols", 80)), int(msg.get("rows", 24)))
            elif kind == "title":
                host.page_title(tid, str(msg.get("title", "")))
            elif kind == "key":
                host.page_key(str(msg.get("key", "")))
            elif kind == "copy":
                host.page_copy(str(msg.get("text", "")))
            elif kind == "paste":
                text = msg.get("text")  # a paste event's own text (else: the clipboard)
                host.page_paste(tid, text if isinstance(text, str) else None)
            elif kind == "menu":
                host.page_menu(tid, bool(msg.get("sel")))
            elif kind == "focus":
                self.page_focused = bool(msg.get("on"))
                host.page_focus(tid, self.page_focused)
            elif kind == "screen":
                host.page_screen(tid, msg)
            elif kind == "links":
                host.page_links(tid, int(msg.get("req", 0)), str(msg.get("text", "")))
            elif kind == "open":
                host.page_open(
                    str(msg.get("path", "")), int(msg.get("line", 0)), int(msg.get("col", 0))
                )
            elif kind == "error":
                log.warning("terminal page: %s", msg.get("message"))
        except Exception:  # a bad message must never take the window down
            log.exception("terminal: handling %r failed", kind)

    def _on_navigating(self, evt: Any) -> None:
        from untitled3000.core.uris import is_page_url

        url = evt.GetURL()
        if is_page_url(url, page_url()):
            return  # the page itself — exactly ours, not any terminal.html
        evt.Veto()  # never navigate the terminal page away
        if url.startswith(("http://", "https://")):
            open_external(url)
