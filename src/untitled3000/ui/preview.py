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
What every web surface shares (backend, message handler, scripts without ``eval``) is in
``ui/webview/``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import wx

from untitled3000.core.async_bridge import Cancellable, run_async
from untitled3000.core.theme import Theme
from untitled3000.ui import webview as _webview
from untitled3000.ui.external import open_external
from untitled3000.ui.webview import (  # re-exported: the shared web view helpers lived here
    add_script_handler,
    missing_webview_text,
    use_data_folder,
    webview_available,
    webview_backend,
)

if TYPE_CHECKING:
    from untitled3000.core.markdown import LinkTarget
    from untitled3000.ui.editor.view import EditorView
    from untitled3000.ui.main_frame import MainFrame

__all__ = [
    "MarkdownPreview",
    "add_script_handler",
    "is_markdown",
    "missing_webview_text",
    "use_data_folder",
    "webview_available",
    "webview_backend",
]

log = logging.getLogger(__name__)

ECHO_GUARD = 0.35  # s: ignore the preview's scroll events after we scrolled it
MARKDOWN_SYNTAXES = frozenset({"markdown"})


def is_markdown(view: EditorView | None) -> bool:
    return view is not None and view.buffer.syntax in MARKDOWN_SYNTAXES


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
        self._rendering = False  # a render is running in the executor
        self._render_again = False  # asked for meanwhile: run once more when it ends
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
        _webview.run_script(self.web, script)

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
        from untitled3000.core.markdown import is_shell_url

        url = evt.GetURL()
        if is_shell_url(url):
            return  # the shell itself — exactly ours, not any shell.html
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
        if self._rendering:  # one render at a time: the next starts when it ends (W-32)
            self._render_again = True
            return
        from untitled3000.core import markdown

        options = self._options()
        if view is not None:
            if not view or view.change_counter == self._version:
                return
            self._version = view.change_counter
            path = view.buffer.path
            text: str | None = view.GetText()
            key = str(path) if path is not None else f"untitled:{view.buffer.id}"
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

        def finished() -> None:
            self._rendering = False
            if self._render_again and self:
                self._render_again = False
                self._schedule(0.0)  # what changed meanwhile

        def done(r: Any) -> None:
            finished()
            if seq != self._render_seq or not self:
                return
            self._call("setDocument", r.payload(key=key))
            if self._fragment and self._ready:
                self.scroll_to_fragment(self._fragment)

        def failed(e: BaseException) -> None:
            finished()
            log.warning("preview render failed: %s", e)

        self._rendering = True
        run_async(
            self.frame.app.runtime,
            self.frame.app.dispatcher,
            _in_executor(render),
            on_done=done,
            on_error=failed,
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
        # another computer: ask before anything (a stat, a read) touches it
        what = markdown.network_prompt(target, current)
        if (
            what is not None
            and target.path is not None
            and not confirm_network_target(self, target.path, what)
        ):
            return
        self._follow(target, current, raw or href)

    def _follow(
        self, target: LinkTarget, current: Path | None, label: str, *, settled: bool = False
    ) -> None:
        """Act on a classified link. A ``directory`` is a claim of the link only: it reaches
        the system (``open_folder``) after ``_settle_directory`` has seen a real folder
        (``settled``) — a file named ``setup.exe/`` would otherwise be run."""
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
            if settled:
                open_folder(target.path)
            else:
                self._settle_directory(target, current, label)
        elif kind in ("external", "mailto"):
            open_external(target.url)
        else:
            self.frame.set_status_message(f"Can't open link: {label}")

    def _settle_directory(self, target: LinkTarget, current: Path | None, label: str) -> None:
        """Stat the claimed folder off the GUI thread, then follow the link as what it really
        is (a folder → the file manager; anything else → the editor). A network target was
        confirmed by ``_link`` already."""
        from untitled3000.core import markdown

        path = target.path
        if path is None:
            return

        def done(settled: LinkTarget) -> None:
            if self:  # the preview may be gone by now
                self._follow(settled, current, label, settled=True)

        run_async(
            self.frame.app.runtime,
            self.frame.app.dispatcher,
            _in_executor(lambda: markdown.settle_directory(target, Path.is_dir)),
            on_done=done,
            on_error=lambda e: log.warning("preview link %s: %s", path, e),
        )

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


def open_folder(path: Path) -> None:
    """Show a folder (checked to be one) in the file manager (tests replace this). macOS:
    selected in Finder (``open -R``), not opened — ``open`` launches a folder that is an
    application bundle (``x.app/``) or another package instead of showing it."""
    from untitled3000 import platform

    argv = platform.reveal_command(path) if platform.IS_MACOS else None
    if argv is not None:
        try:
            subprocess.Popen(argv)
            return
        except OSError:
            log.warning("preview: %s failed", argv)
            return  # never fall back to ``open <folder>``
    wx.LaunchDefaultApplication(str(path))


def confirm_network_target(parent: wx.Window, path: Path, what: Literal["folder", "file"]) -> bool:
    """Ask before a preview link touches a folder / file on another computer (tests replace
    this). Nothing has contacted that server yet."""
    from untitled3000.ui import dialogs

    where = "in the file manager" if what == "folder" else "in the editor"
    return dialogs.confirm(
        parent,
        f"This link points to a {what} on another computer:\n\n{path}\n\nOpen it {where}?",
        action=f"Open {what.capitalize()}",
    )


def _same(a: Path, b: Path) -> bool:
    try:
        return a.resolve() == b.resolve()
    except OSError:
        return str(a).casefold() == str(b).casefold()


async def _in_executor[T](fn: Callable[[], T]) -> T:
    return await asyncio.get_running_loop().run_in_executor(None, fn)
