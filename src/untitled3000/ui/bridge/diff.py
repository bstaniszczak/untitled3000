r"""``openDiff``: Claude Code's proposed changes in a diff tab with Accept / Reject.

The tab (:class:`DiffPage`, not an editor page: it is never saved in the session) shows a
unified diff of the file on disk → the proposal, read-only, with a bar on top: what is
proposed, Accept, Reject, and a warning when the file has unsaved changes in the editor.

The ``openDiff`` call waits (asynchronously — the GUI never blocks) until the user decides:

* **Accept** → ``FILE_SAVED`` + the new content; Claude Code then writes the file itself
  (the protocol: the editor does not write it), and an open, unmodified tab of the file
  reloads through the file watcher. The diff tab closes. A few seconds later the file is
  checked: if Claude Code did not write it, the accepted text is put into the file's tab
  as one undoable, unsaved change, so an accepted edit is never lost.
* **Reject** (or closing the tab) → ``DIFF_REJECTED``; the tab closes, the file is untouched.

``close_tab`` / ``closeAllDiffTabs`` close tabs by name (a pending one counts as rejected);
a client that disconnects takes its pending diffs with it (nobody is waiting for the
answer any more).
"""

from __future__ import annotations

import asyncio
import difflib
import functools
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import wx

from untitled3000.core.async_bridge import run_async
from untitled3000.core.buffer import Buffer
from untitled3000.core.textfile import BinaryFileError, read_text_file
from untitled3000.services.claude_bridge import protocol as P
from untitled3000.ui.editor.styling import colour
from untitled3000.ui.editor.view import EditorView

if TYPE_CHECKING:
    from untitled3000.core.theme import Theme
    from untitled3000.services.claude_bridge.server import Bridge, ClientInfo, ToolCall, ToolReply
    from untitled3000.ui.bridge.service import ClaudeBridgeService
    from untitled3000.ui.main_frame import MainFrame

log = logging.getLogger(__name__)

type DiffState = Literal["pending", "accepted", "rejected", "closed"]

#: Seconds after Accept at which the file is checked for the accepted content.
VERIFY_AFTER: tuple[float, ...] = (3.0, 10.0)


def _norm(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


@dataclass(eq=False)
class DiffSession:
    bridge: Bridge
    client_id: int
    tab_name: str
    path: Path  # the editor's path of the file to change (new_file_path)
    shown_path: str  # as Claude Code sees it
    old_text: str
    new_text: str
    is_new: bool
    reply: ToolReply
    state: DiffState = "pending"
    page: DiffPage | None = None
    added: int = 0
    removed: int = 0
    diff_text: str = field(default="", repr=False)


def pre_image_cap(max_file_kb: object) -> int:
    """The biggest file whose bytes ``openDiff`` reads for the agent changes review: the
    local history's per-file limit (a pre-image bigger than that is not kept)."""
    try:
        kb = int(max_file_kb)  # type: ignore[call-overload]
    except TypeError, ValueError:
        kb = 2048
    return max(0, kb) * 1024


def unified(session_old: str, session_new: str, name: str, *, is_new: bool) -> tuple[str, int, int]:
    """``(diff text, lines added, lines removed)`` (line endings normalised)."""
    a = _norm(session_old).splitlines(keepends=True)
    b = _norm(session_new).splitlines(keepends=True)
    lines = list(
        difflib.unified_diff(
            a, b, fromfile="/dev/null" if is_new else f"a/{name}", tofile=f"b/{name}", n=3
        )
    )
    added = sum(1 for ln in lines if ln.startswith("+") and not ln.startswith("+++"))
    removed = sum(1 for ln in lines if ln.startswith("-") and not ln.startswith("---"))
    text = "".join(
        ln if ln.endswith("\n") else ln + "\n\\ No newline at end of file\n" for ln in lines
    )
    return text or "(no changes)\n", added, removed


class DiffPage(wx.Panel):
    """A diff tab: the decision bar + the unified diff (read-only)."""

    def __init__(self, parent: wx.Window, controller: DiffController, session: DiffSession) -> None:
        super().__init__(parent, style=wx.BORDER_NONE)
        self.notebook: Any = parent  # the workspace's EditorTabs
        self.controller = controller
        self.session = session
        frame = controller.frame
        self.bar = wx.Panel(self)
        bold = self.GetFont().Bold()
        what = "create" if session.is_new else "change"
        self.title = wx.StaticText(
            self.bar, label=f"Claude Code proposes to {what} {session.path.name}"
        )
        self.title.SetFont(bold)
        self.detail = wx.StaticText(
            self.bar, label=f"{session.shown_path}    +{session.added}  -{session.removed}"
        )
        self.note = wx.StaticText(self.bar, label="")
        self.accept_btn = wx.Button(self.bar, label="&Accept")
        self.accept_btn.SetToolTip("Accept the changes: Claude Code writes the file")
        self.reject_btn = wx.Button(self.bar, label="&Reject")
        self.reject_btn.SetToolTip("Reject the changes and close this tab")
        self.accept_btn.Bind(wx.EVT_BUTTON, lambda e: controller.accept(self.session))
        self.reject_btn.Bind(wx.EVT_BUTTON, lambda e: controller.reject(self.session))
        texts = wx.BoxSizer(wx.VERTICAL)
        texts.Add(self.title, 0)
        texts.Add(self.detail, 0, wx.TOP, 2)
        texts.Add(self.note, 0, wx.TOP, 2)
        row = wx.BoxSizer(wx.HORIZONTAL)
        row.Add(texts, 1, wx.ALIGN_CENTER_VERTICAL | wx.ALL, 8)
        row.Add(self.accept_btn, 0, wx.ALIGN_CENTER_VERTICAL | wx.ALL, 4)
        row.Add(self.reject_btn, 0, wx.ALIGN_CENTER_VERTICAL | wx.TOP | wx.BOTTOM | wx.RIGHT, 4)
        self.bar.SetSizer(row)
        self.view = EditorView(
            self, Buffer(syntax="diff", title=session.tab_name, untitled_index=0)
        )
        self.view.no_sticky_scroll = True  # a proposal's diff has no scopes worth pinning
        self.view.configure(frame.app.settings, frame.app.theme)
        self.view.set_syntax("diff")
        self.view.SetText(session.diff_text)
        self.view.EmptyUndoBuffer()
        self.view.SetSavePoint()
        self.view.SetReadOnly(True)
        self.view.GotoPos(0)
        outer = wx.BoxSizer(wx.VERTICAL)
        outer.Add(self.bar, 0, wx.EXPAND)
        outer.Add(self.view, 1, wx.EXPAND)
        self.SetSizer(outer)
        self.apply_theme(frame.app.theme)
        self.Bind(wx.EVT_WINDOW_DESTROY, self._on_destroy)

    def set_note(self, text: str) -> None:
        self.note.SetLabel(text)
        self.note.Show(bool(text))
        self.bar.Layout()
        self.Layout()

    def apply_theme(self, theme: Theme) -> None:
        get = theme.color
        bg = colour(get("conflict_background", get("chrome_background", "#3a3d41")))
        fg = colour(get("conflict_foreground", get("foreground", "#ffffff")))
        self.bar.SetBackgroundColour(bg)
        for t in (self.title, self.detail, self.note):
            t.SetForegroundColour(fg)
        self.view.configure(self.controller.frame.app.settings, theme)
        self.bar.Refresh()

    def _on_destroy(self, evt: wx.WindowDestroyEvent) -> None:
        if evt.GetEventObject() is self:
            self.controller.page_destroyed(self)
        evt.Skip()


class DiffController:
    def __init__(self, frame: MainFrame, service: ClaudeBridgeService) -> None:
        self.frame = frame
        self.service = service
        self.sessions: list[DiffSession] = []

    # -- openDiff ---------------------------------------------------------------------------
    def open(self, bridge: Bridge, call: ToolCall, reply: ToolReply) -> None:
        args = call.arguments
        tab = str(args["tab_name"])
        old_path = call.host_path(str(args["old_file_path"]))
        new_path = call.host_path(str(args["new_file_path"]))
        new_text = str(args["new_file_contents"])
        for s in self.find(bridge, tab):  # a new proposal for the same tab replaces it
            self._resolve(s, "rejected")
            self._close_page(s)
        app = self.frame.app
        settings = app.settings
        reader = functools.partial(
            read_text_file,
            old_path,
            fallback_encoding=str(settings.get("files.fallback_encoding", "system")),
        )

        listeners = list(self.service.open_diff_listeners)
        if not settings.get("agent_changes.enabled", True):
            listeners = []
        cap = pre_image_cap(settings.get("history.max_file_kb", 2048))
        pre: list[tuple[bytes | None, int]] = []  # the file's bytes before the change

        def read() -> tuple[str, bool, tuple[str, int, int]]:
            if listeners:  # the agent changes review keeps them as the pre-image
                as_of = int(time.time() * 1000)
                try:
                    if new_path.stat().st_size <= cap:  # bigger ones are not kept anyway
                        pre.append((new_path.read_bytes(), as_of))
                except FileNotFoundError:
                    pre.append((None, as_of))
                except OSError as e:
                    log.debug("openDiff: %s not read for the review: %s", new_path, e)
            try:
                old, is_new = reader().text, False
            except FileNotFoundError:
                old, is_new = "", True
            # difflib of a big file takes seconds: off the GUI thread (W-28)
            return old, is_new, unified(old, new_text, new_path.name, is_new=is_new)

        async def work() -> tuple[str, bool, tuple[str, int, int]]:
            return await asyncio.get_running_loop().run_in_executor(None, read)

        def loaded(result: tuple[str, bool, tuple[str, int, int]]) -> None:
            old_text, is_new, diffed = result
            for fn in listeners if pre else ():
                try:
                    fn(bridge.project_root, new_path, pre[0][0], pre[0][1])
                except Exception:
                    log.exception("openDiff listener failed")
            s = DiffSession(
                bridge,
                call.client.id,
                tab,
                new_path,
                call.target_path(new_path),
                old_text,
                new_text,
                is_new,
                reply,
            )
            s.diff_text, s.added, s.removed = diffed
            if self.service.bridge_of(bridge.project_root) is not bridge:
                reply(P.ToolError("the bridge was stopped"))
                return
            self.sessions.append(s)
            self._show(s)

        def failed(exc: BaseException) -> None:
            why = "a binary file" if isinstance(exc, BinaryFileError) else str(exc)
            reply(P.ToolError(f"Cannot read {call.target_path(old_path)}: {why}"))

        run_async(app.runtime, app.dispatcher, work(), on_done=loaded, on_error=failed)

    def _show(self, s: DiffSession) -> None:
        frame = self.frame
        shown = self.service.is_shown(s.bridge)
        nb = frame.notebook if shown else self._parked_notebook(s.bridge)
        if nb is None:
            self._resolve(s, "rejected")
            return
        page = DiffPage(nb, self, s)
        s.page = page
        view = self.service.tools.find_view(s.bridge, s.path)
        if view is not None and view.dirty:
            page.set_note(
                "You have unsaved changes in this file — after Accept, the editor asks "
                "which version to keep."
            )
        else:
            page.set_note("")
        nb.AddPage(page, s.tab_name, select=True)
        if shown:
            frame.set_status_message(
                f"Claude Code proposes changes to {s.path.name}: Accept or Reject", 10
            )
        else:
            self.service.tools._background(s.bridge, f"proposes changes to {s.path.name}")

    def _parked_notebook(self, bridge: Bridge) -> Any:
        from untitled3000.core.session import session_key

        ws = self.frame.workspace.warm.get(session_key(bridge.project_root))
        return ws.notebook if ws is not None else None

    # -- decisions --------------------------------------------------------------------------
    def accept(self, s: DiffSession) -> None:
        if s.state != "pending":
            return
        self._resolve(s, "accepted")
        self._close_page(s)
        self.frame.set_status_message(f"Accepted the changes to {s.path.name}")
        self._verify(s, 0)

    def reject(self, s: DiffSession) -> None:
        if s.state != "pending":
            return
        self._resolve(s, "rejected")
        self._close_page(s)
        self.frame.set_status_message(f"Rejected the changes to {s.path.name}")

    def _resolve(self, s: DiffSession, state: DiffState) -> None:
        if s.state != "pending":
            return
        s.state = state
        if state == "accepted":
            s.reply(P.diff_saved(s.new_text))
        elif state == "rejected":
            s.reply(P.diff_rejected(s.tab_name))

    def _close_page(self, s: DiffSession) -> None:
        page, s.page = s.page, None
        if s in self.sessions and s.state != "accepted":
            self.sessions.remove(s)
        if page is None or not page:
            return
        nb: Any = page.notebook
        idx = nb.GetPageIndex(page) if nb else -1
        if idx >= 0:
            nb.DeletePage(idx)
        else:
            page.Destroy()

    def page_destroyed(self, page: DiffPage) -> None:
        """The tab was closed (its close button, a project discarded, the window closing):
        a pending proposal counts as rejected."""
        s = page.session
        if s.page is page:
            s.page = None
        if s.state == "pending":
            self._resolve(s, "rejected")
        if s in self.sessions and s.state != "accepted":
            self.sessions.remove(s)

    # -- after Accept: did Claude Code write the file? ----------------------------------------
    def _verify(self, s: DiffSession, attempt: int) -> None:
        if attempt >= len(VERIFY_AFTER):
            self._fallback(s)
            return

        def check() -> None:
            if not self.frame:
                return

            def read() -> str | None:
                try:
                    return read_text_file(s.path).text
                except OSError, ValueError:
                    return None

            async def work() -> str | None:
                return await asyncio.get_running_loop().run_in_executor(None, read)

            def got(text: str | None) -> None:
                if text is not None and _norm(text) == _norm(s.new_text):
                    self._forget(s)
                    return
                self._verify(s, attempt + 1)

            app = self.frame.app
            run_async(app.runtime, app.dispatcher, work(), on_done=got)

        delay = VERIFY_AFTER[attempt] - (VERIFY_AFTER[attempt - 1] if attempt else 0.0)
        self.frame.app.dispatcher.call_later(delay, check)

    def _forget(self, s: DiffSession) -> None:
        s.state = "closed"
        if s in self.sessions:
            self.sessions.remove(s)

    def _fallback(self, s: DiffSession) -> None:
        """Claude Code did not write the accepted content: put it into the file's tab as
        one undoable, unsaved change."""
        self._forget(s)
        frame = self.frame
        if not frame or not self.service.is_shown(s.bridge):
            log.warning("accepted Claude Code changes to %s were not written", s.path)
            return

        def arrived(view: EditorView) -> None:
            eol = view.buffer.fmt.eol
            text = _norm(s.new_text).replace("\n", eol)
            if view.GetText() == text:
                return
            view.BeginUndoAction()
            try:
                view.SetText(text)
            finally:
                view.EndUndoAction()
            frame.set_status_message(
                f"Claude Code did not write {s.path.name}: the accepted changes are in the "
                "editor, unsaved",
                15,
            )

        if s.is_new and frame.find_view(s.path) is None:
            view = frame.new_file()
            view.SetText(_norm(s.new_text))
            frame.set_status_message(
                f"Claude Code did not create {s.path.name}: its content is in a new tab", 15
            )
            return
        frame.open_file(s.path, focus=False, then=arrived)

    # -- close_tab / closeAllDiffTabs / disconnects -------------------------------------------
    def find(self, bridge: Bridge | None, tab_name: str | None = None) -> list[DiffSession]:
        return [
            s
            for s in self.sessions
            if (bridge is None or s.bridge is bridge)
            and (tab_name is None or s.tab_name == tab_name)
            and s.state == "pending"
        ]

    def close_tab(self, bridge: Bridge, tab_name: str) -> None:
        for s in self.find(bridge, tab_name):
            self._resolve(s, "rejected")
            self._close_page(s)

    def close_all(self, bridge: Bridge | None, *, destroying: bool = False) -> int:
        n = 0
        for s in self.find(bridge):
            if s.page is not None:
                n += 1
            self._resolve(s, "rejected")
            if destroying:
                s.page = None
                if s in self.sessions:
                    self.sessions.remove(s)
            else:
                self._close_page(s)
        return n

    def client_gone(self, bridge: Bridge, client: ClientInfo) -> None:
        for s in [x for x in self.sessions if x.bridge is bridge and x.client_id == client.id]:
            if s.state == "pending":
                s.state = "closed"  # its request was cancelled: nobody waits for an answer
                self._close_page(s)

    def bridge_stopped(self, bridge: Bridge) -> None:
        for s in [x for x in self.sessions if x.bridge is bridge]:
            if s.state == "pending":
                s.state = "closed"
                self._close_page(s)

    # -- UI -----------------------------------------------------------------------------------
    def active_page(self) -> DiffPage | None:
        page = self.frame.areas.active.active_page()  # the window you work in, not only main
        if isinstance(page, DiffPage) and page.session.state == "pending":
            return page
        return None

    def pages(self) -> list[DiffPage]:
        return [s.page for s in self.sessions if s.page is not None and s.page]

    def apply_theme(self, theme: Theme) -> None:
        for page in self.pages():
            page.apply_theme(theme)
