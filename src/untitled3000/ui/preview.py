"""Markdown preview inside a Markdown tab.

Every Markdown tab (``EditorPage``) can show its rendered preview in two layouts, switched
per tab (default: ``markdown.preview.layout``):

* **tabs** — a bar at the bottom of the tab: *Edit* | *Preview* (one of them is shown);
* **side by side** — editor on the left, preview on the right (scrolling together).

``MarkdownPreview`` is the WebView widget (WebView2 on Windows, WebKitGTK on Linux,
WKWebView on macOS) for one editor view. It loads the preview shell
**once** from ``data/preview/shell.html`` (file URL: local images and our scripts load, CSP
forbids any network) and is then driven through its JS API (``U3K.setTheme /
setDocument / scrollToLine``, docs/dev/markdown-preview.md). Rendering
(``core.markdown.render``) runs in the executor, debounced while typing. The WebView is
created the first time the preview is shown (≈ 0.4 s), never when a file is opened.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

import wx

from untitled3000.core.async_bridge import Cancellable, run_async
from untitled3000.core.theme import Theme

if TYPE_CHECKING:
    from untitled3000.ui.editor.view import EditorView
    from untitled3000.ui.main_frame import MainFrame

log = logging.getLogger(__name__)

ECHO_GUARD = 0.35  # s: ignore the preview's scroll events after we scrolled it
MARKDOWN_SYNTAXES = frozenset({"markdown"})


def is_markdown(view: EditorView | None) -> bool:
    return view is not None and view.buffer.syntax in MARKDOWN_SYNTAXES


def webview_backend() -> Any:
    """The WebView engine: WebView2 (Edge) on Windows — wx's default there is the old IE
    engine — and the platform default elsewhere (WebKitGTK on Linux, WKWebView on macOS)."""
    import wx.html2 as html2

    if wx.Platform == "__WXMSW__":
        return html2.WebViewBackendEdge
    return html2.WebViewBackendDefault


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


def webview_available() -> bool:
    try:  # Linux: wx's webview library fails to load when WebKitGTK is not installed
        import wx.html2 as html2
    except ImportError:
        return False
    return bool(html2.WebView.IsBackendAvailable(webview_backend()))


def missing_webview_text() -> str:
    if wx.Platform == "__WXMSW__":
        return "The preview needs the Microsoft Edge WebView2 runtime."
    if wx.Platform == "__WXGTK__":
        return "The preview needs WebKitGTK (Ubuntu: the libwebkit2gtk-4.1-0 package)."
    return "The preview needs a web view, which is not available here."


def use_data_folder(folder: Path) -> None:
    """Keep WebView2's profile (cache, cookies) in our data dir instead of
    ``%LOCALAPPDATA%\\<exe name>``; read once per process when the first WebView starts."""
    os.environ["WEBVIEW2_USER_DATA_FOLDER"] = str(folder)


class MarkdownPreview(wx.Panel):
    def __init__(self, parent: wx.Window, frame: MainFrame, view: EditorView | None = None) -> None:
        super().__init__(parent)
        self.frame = frame
        self.view = view  # source: an editor tab, or None → a file (``show_file``, docs)
        self.doc_path: Path | None = None
        self.doc_text: str | None = None  # file mode: shown instead of the file's content
        # Markdown links: None → open as a tab (like the source tab); set → the docs viewer
        # navigates in place
        self.on_markdown_link: Callable[[Path, str], None] | None = None
        self.web: Any = None
        self._built = False
        self._ready = False
        self._pending: dict[str, str] = {}  # JS function → latest JSON argument (until ready)
        self._timer: Cancellable | None = None
        self._render_seq = 0
        self._version = -1
        self._ignore_scroll_until = 0.0
        self._last_line = -1
        self._fragment = ""  # scroll target after the next render (links with #anchor)
        self.rendered_chars = -1  # text length the page reported after the last setDocument
        self._sizer = wx.BoxSizer(wx.VERTICAL)
        self.SetSizer(self._sizer)

    # -- building ---------------------------------------------------------------------------
    def ensure_built(self) -> bool:
        """Create the WebView (first show). False when no WebView2 runtime is available."""
        if self._built:
            return self.web is not None
        self._built = True
        import wx.html2 as html2

        if not webview_available():
            msg = wx.StaticText(self, label=missing_webview_text())
            self._sizer.Add(msg, 1, wx.EXPAND | wx.ALL, 12)
            self.Layout()
            return False
        web = html2.WebView.New(self, backend=webview_backend())
        web.EnableContextMenu(False)
        dev = bool(self.frame.app.settings.get("markdown.preview.dev_tools", False))
        web.EnableAccessToDevTools(dev)
        add_script_handler(self, web, self._on_message)
        web.Bind(html2.EVT_WEBVIEW_NAVIGATING, self._on_navigating)
        web.Bind(html2.EVT_WEBVIEW_NEWWINDOW, lambda e: e.Veto())
        self._sizer.Add(web, 1, wx.EXPAND)
        self.web = web
        self.Layout()
        from untitled3000.core.markdown import shell_url

        web.LoadURL(shell_url())
        self.apply_theme(self.frame.app.theme)
        self.refresh(now=True)
        return True

    @property
    def ready(self) -> bool:
        return self._ready

    def apply_theme(self, theme: Theme) -> None:
        self.SetBackgroundColour(wx.Colour(theme.color("background")))
        if self._built:
            self._call("setTheme", self._theme_vars(theme))

    def _theme_vars(self, theme: Theme) -> dict[str, Any]:
        from untitled3000.core.markdown import theme_vars

        get = self.frame.app.settings.get
        return theme_vars(
            theme,
            font_family=str(get("markdown.preview.font_face", "") or "") or None,
            font_size=float(get("markdown.preview.font_size", 11) or 11),
            mono_family=str(get("editor.font_face", "Consolas")),
        )

    def _options(self) -> Any:
        from untitled3000.core.markdown import RenderOptions

        get = self.frame.app.settings.get
        return RenderOptions(
            linkify=bool(get("markdown.preview.linkify", True)),
            breaks=bool(get("markdown.preview.breaks", False)),
            typographer=bool(get("markdown.preview.typographer", False)),
            front_matter="hide" if get("markdown.preview.front_matter") == "hide" else "table",
            task_toggle=bool(get("markdown.preview.task_toggle", False)),
        )

    # -- JS bridge --------------------------------------------------------------------------
    def _call(self, fn: str, arg: Any) -> None:
        payload = json.dumps(arg, ensure_ascii=False)
        if not self._ready or self.web is None:
            self._pending[fn] = payload
            return
        self.run_script(f"window.U3K && U3K.{fn}({payload});")

    def run_script(self, script: str) -> None:
        """Run JavaScript in the page, fire and forget. Linux / macOS: straight into the
        engine — wx's ``RunScriptAsync`` wraps it in ``eval()``, which the page's CSP
        forbids there (``platform.webview``)."""
        from untitled3000.platform import webview

        if self.web is None:
            return
        if wx.Platform == "__WXMSW__" or not webview.run_script(
            self.web.GetNativeBackend(), script
        ):
            self.web.RunScriptAsync(script)

    def _flush(self) -> None:
        pending, self._pending = self._pending, {}
        for fn in ("setTheme", "setDocument", "scrollToLine"):  # this order
            if fn in pending:
                self.run_script(f"window.U3K && U3K.{fn}({pending[fn]});")

    def _on_message(self, evt: Any) -> None:
        try:
            msg = json.loads(evt.GetString())
        except ValueError, TypeError:
            return
        kind = msg.get("type")
        if kind == "ready":
            self._ready = True
            self._flush()
            if self._fragment:
                self.scroll_to_fragment(self._fragment)
        elif kind == "rendered":
            self.rendered_chars = int(msg.get("chars", 0))
        elif kind == "scroll":
            self._preview_scrolled(float(msg.get("line", 0)))
        elif kind == "link":
            self._link(str(msg.get("href", "")), str(msg.get("raw", "")))
        elif kind == "toggle_task":
            self._toggle_task(int(msg.get("line", -1)))
        elif kind == "error":
            log.warning("preview script error: %s", msg)

    def _on_navigating(self, evt: Any) -> None:
        url = evt.GetURL()
        if url.startswith("file:") and url.split("#")[0].endswith("shell.html"):
            return  # the shell itself
        evt.Veto()  # links are handled through messages; never navigate the shell away
        self._link(url, url)

    # -- content ----------------------------------------------------------------------------
    def text_changed(self) -> None:
        if self._built and self.IsShownOnScreen():
            delay = float(self.frame.app.settings.get("markdown.preview.debounce_ms", 150) or 0)
            self._schedule(delay / 1000.0)

    def refresh(self, *, now: bool = False) -> None:
        """Render if the text changed since the last render (e.g. the preview became
        visible after edits made while it was hidden)."""
        if self._built:
            self._schedule(0.0 if now else 0.05)

    def _schedule(self, delay: float) -> None:
        if self._timer is not None:
            self._timer.cancel()
        self._timer = self.frame.app.dispatcher.call_later(delay, self._render_now)

    def show_file(self, path: Path, fragment: str = "", *, text: str | None = None) -> None:
        """File mode (documentation viewer): render ``path`` read from disk, or ``text``
        in its place (e.g. the changelog cut down to what is new; links still resolve
        against ``path``)."""
        self.doc_path = path
        self.doc_text = text
        self._fragment = fragment
        self._version = -1
        if self.ensure_built():
            self.refresh(now=True)

    def _render_now(self) -> None:
        self._timer = None
        view = self.view
        if not self:
            return
        from untitled3000.core import markdown

        options = self._options()
        if view is not None:
            if not view or view.change_counter == self._version:
                return
            self._version = view.change_counter
            path = view.buffer.path
            text: str | None = view.GetText()
            key = str(path) if path is not None else f"untitled:{id(view)}"
        else:
            path = self.doc_path
            if path is None or self._version == 0:
                return
            self._version = 0
            text = self.doc_text  # None: read in the executor
            key = str(path)
        self._render_seq += 1
        seq = self._render_seq
        base = path.parent if path is not None else None

        def job() -> Any:
            source = text if text is not None else path.read_text(encoding="utf-8")  # type: ignore[union-attr]
            return markdown.render(source, base_dir=base, options=options)

        render = job

        def done(r: Any) -> None:
            if seq != self._render_seq or not self:
                return
            self._call("setDocument", r.payload(key=key))
            if self._fragment and self._ready:
                self.scroll_to_fragment(self._fragment)

        run_async(
            self.frame.app.runtime,
            self.frame.app.dispatcher,
            _in_executor(render),
            on_done=done,
            on_error=lambda e: log.warning("preview render failed: %s", e),
        )

    # -- scroll sync ------------------------------------------------------------------------
    def sync_scroll(self, *, force: bool = False) -> None:
        """Editor → preview (editor scrolled, or the preview became visible)."""
        if not self._built or not self.view:
            return
        if not force and not self.frame.app.settings.get("markdown.preview.scroll_sync", True):
            return
        view = self.view
        line = view.DocLineFromVisible(view.GetFirstVisibleLine())
        if line == self._last_line and not force:
            return
        self._last_line = line
        self._ignore_scroll_until = time.monotonic() + ECHO_GUARD
        self._call("scrollToLine", line)

    def _preview_scrolled(self, line: float) -> None:
        view = self.view
        if not view or time.monotonic() < self._ignore_scroll_until:
            return  # gone, or the echo of our own scrollToLine
        if not self.frame.app.settings.get("markdown.preview.scroll_sync", True):
            return
        doc_line = max(0, min(int(line), view.GetLineCount() - 1))
        self._last_line = doc_line
        view.SetFirstVisibleLine(view.VisibleFromDocLine(doc_line))

    def scroll_to_fragment(self, fragment: str) -> None:
        self._fragment = fragment
        if self.web is None or not self._ready:
            return
        self._fragment = ""
        frag = json.dumps(fragment.lstrip("#"))
        self.run_script(
            "(function(f){var e=document.getElementById(f)||"
            f"document.getElementById(decodeURIComponent(f));if(e)e.scrollIntoView();}})({frag});"
        )

    # -- links ------------------------------------------------------------------------------
    def _link(self, href: str, raw: str) -> None:
        from untitled3000.core import markdown

        current = self.view.buffer.path if self.view else self.doc_path
        target = markdown.classify_link(href or raw, current)
        kind = target.kind
        if kind == "anchor":
            return
        if kind == "markdown" and target.path is not None:
            if current is not None and _same(target.path, current):
                if target.fragment:
                    self.scroll_to_fragment(target.fragment)
            elif self.on_markdown_link is not None:
                self.on_markdown_link(target.path, target.fragment or "")
            else:
                # another page: its own tab, shown the same way as this one
                page = self.view.page if self.view else None
                layout = page.current_layout() if page is not None else None
                self.frame.open_markdown(
                    target.path, preview=True, fragment=target.fragment, layout=layout
                )
        elif kind == "file" and target.path is not None:
            self.frame.open_file(target.path)
        elif kind == "directory" and target.path is not None:
            wx.LaunchDefaultApplication(str(target.path))
        elif kind in ("external", "mailto"):
            wx.LaunchDefaultBrowser(target.url or href)
        else:
            self.frame.set_status_message(f"Can't open link: {raw or href}")

    def _toggle_task(self, line: int) -> None:
        """Click on a task checkbox (``markdown.preview.task_toggle``): edit the source."""
        from untitled3000.core.markdown import toggle_task

        view = self.view
        if not view or line < 0 or line >= view.GetLineCount():
            return
        text = view.GetLine(line).rstrip("\r\n")
        hit = toggle_task(text)
        if hit is None:
            return
        index, mark = hit
        start = view.PositionFromLine(line) + len(text[:index].encode("utf-8"))
        view.SetTargetRange(start, start + len(text[index].encode("utf-8")))
        view.ReplaceTarget(mark)


def _same(a: Path, b: Path) -> bool:
    try:
        return a.resolve() == b.resolve()
    except OSError:
        return str(a).casefold() == str(b).casefold()


async def _in_executor[T](fn: Callable[[], T]) -> T:
    return await asyncio.get_running_loop().run_in_executor(None, fn)
