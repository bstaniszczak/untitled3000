"""The "Edit Preview" pane: a multi-file workspace edit shown before it is applied.

A bottom-dock AUI pane (floatable like the console) with one web page
(``data/webview/diff/edit_preview.html``, the diff view's CSS reused) in a
:class:`~untitled3000.ui.webview.page.WebPage`. ``ui/lsp/edits.py`` hands it a
:class:`~untitled3000.core.edit_preview_session.PreviewRequest` (:meth:`EditPreviewPane.show`);
the state — what is checked / expanded, the stale notice — lives in the wx-free
:class:`~untitled3000.core.edit_preview_session.PreviewSession`, this class only connects it
to the page and the window.

* One preview at a time: a new one replaces the open one (which counts as Cancel).
* Non-modal; Apply / Cancel hide the pane. Closing the pane, hiding it with
  *View: Toggle Edit Preview*, closing the window or switching the project is Cancel, so a
  language server waiting for its ``workspace/applyEdit`` answer always gets one.
* Every message from the page is validated (``parse_command``) and handled after the web
  view's callback returns (``Dispatcher.post``).
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any

import wx

from untitled3000.core import webview as rules
from untitled3000.core.edit_preview_session import (
    OpenAt,
    PreviewRequest,
    PreviewSession,
    parse_command,
)
from untitled3000.core.paths import is_inside, package_data_dir, path_key
from untitled3000.core.workspace_edit import DECLINED

if TYPE_CHECKING:
    from untitled3000.core.theme import Theme
    from untitled3000.ui.lsp.edit_undo import AppliedEdit
    from untitled3000.ui.main_frame import MainFrame

log = logging.getLogger(__name__)

PANE = "edit_preview"


def _same_project(request_root: Path | None, left: Path | None) -> bool:
    """A preview of ``request_root`` belongs to the workspace ``left`` (None: any)."""
    if left is None or request_root is None:
        return True
    return path_key(request_root) == path_key(left) or is_inside(request_root, left)


class EditPreviewPane(wx.Panel):
    def __init__(self, parent: wx.Window, frame: MainFrame) -> None:
        super().__init__(parent)
        from untitled3000.ui.webview.page import WebPage

        self.frame = frame
        self.app = frame.app
        self.session: PreviewSession | None = None
        #: the last applied multi-file edit, for ``edit.undo_multi_file_edit``
        self.applied: AppliedEdit | None = None
        self.page = WebPage(
            self,
            root=package_data_dir() / "webview" / "diff",
            entry="edit_preview.html",
            label="edit-preview",
            boot=self._boot,
            on_event=self._on_event,
            what="The edit preview",
            key_frame=lambda: frame if frame else None,
        )
        sizer = wx.BoxSizer(wx.VERTICAL)
        sizer.Add(self.page, 1, wx.EXPAND)
        self.SetSizer(sizer)
        self._theme = frame.ext.on_theme(self.apply_theme)

    # -- state --------------------------------------------------------------------------------
    @property
    def pending(self) -> bool:
        """A preview is waiting for the user's decision."""
        return self.session is not None

    def is_current(self, request: PreviewRequest) -> bool:
        return self.session is not None and self.session.request is request

    def has_focus(self, focus: wx.Window | None) -> bool:
        """The context key ``edit_preview_focus``: the page has the keyboard focus."""
        return self.page.built and self.page.has_focus(focus)

    # -- from edits.py ------------------------------------------------------------------------
    def show(self, request: PreviewRequest) -> None:
        """Show ``request`` (replacing an open preview, which is declined)."""
        if self.session is not None:
            self._finish(DECLINED, hide=False)
        self.session = PreviewSession(request)
        self.frame.panes.show(PANE, True)
        self.frame.after_layout_change()
        self.page.ensure_built()
        self._send_state()
        self.page.focus_page()

    def mark_stale(self, request: PreviewRequest, message: str) -> None:
        """Apply found a file that changed since: nothing was changed; the pane says which
        and offers Refresh."""
        if not self.is_current(request) or self.session is None:
            return
        request.committed = False
        self.session.mark_stale(message)
        self._send_state()

    def dismiss(self, request: PreviewRequest) -> None:
        """The edit was applied (or failed for another reason): hide the pane, no callback."""
        if self.is_current(request):
            self.session = None
            self._clear()

    # -- cancelling ---------------------------------------------------------------------------
    def cancel_pending(self, reason: str = DECLINED) -> None:
        """Cancel the open preview (project switch, window close, hiding the pane)."""
        if self.session is not None:
            self._finish(reason)

    def workspace_left(self, root: Path | None = None) -> None:
        """A project switch (``root``: the workspace that was left; None: any) / the window
        closing: cancel the open preview if it belongs to that project and drop the undo
        record of the last edit."""
        s = self.session
        if s is not None and _same_project(s.request.root, root):
            self._finish(DECLINED)
        if self.applied is not None and _same_project(self.applied.project, root):
            self.applied = None

    def server_stopped(self, server: str, root: Path | None = None) -> None:
        """A language server of project ``root`` stopped: its waiting edit can no longer be
        answered (another project's server of the same name is not affected)."""
        s = self.session
        if s is not None and s.request.server == server and s.request.root == root:
            self._finish(f"language server {server} stopped")

    def on_pane_closed(self) -> None:
        """The user closed the pane with its own close button."""
        if self.session is not None:
            self._finish(DECLINED, hide=False)

    def _finish(self, reason: str, *, hide: bool = True) -> None:
        if self.session is not None and self.session.request.committed:
            return  # Apply is writing: it answers by itself, a Cancel now would be a second
        session, self.session = self.session, None
        if hide:
            self._clear()
        if session is not None:
            session.request.cancel(reason)

    def _clear(self) -> None:
        if self.frame.panes.is_shown(PANE):
            self.frame.panes.show(PANE, False)
            self.frame.after_layout_change()
        self._post({"type": "clear"})

    # -- commands (edit_preview.*) ------------------------------------------------------------
    def apply(self) -> None:
        self._on_command({"type": "apply"})

    def cancel(self) -> None:
        self._on_command({"type": "cancel"})

    def select_all(self, all_: bool = True) -> None:
        self._on_command({"type": "select", "all": all_})

    # -- page ---------------------------------------------------------------------------------
    def _boot(self) -> dict[str, Any]:
        from untitled3000.ui.diffview.tab import theme_payload

        return {"data": None, "state": None, "theme": theme_payload(self.app), "dialog": False}

    def apply_theme(self, _theme: Theme | None = None) -> None:
        if not self or not self.page.built:
            return
        from untitled3000.ui.diffview.tab import theme_payload

        self.page.apply_theme(
            rules.encode_json(theme_payload(self.app), max_bytes=rules.MAX_POST_BYTES)
        )

    def _post(self, msg: dict[str, Any]) -> None:
        if not self or not self.page.built:
            return
        try:
            self.page.send(rules.encode_json(msg, max_bytes=rules.MAX_POST_BYTES, what="preview"))
        except (TypeError, ValueError) as e:
            log.warning("edit preview: message not sent: %s", e)

    def _send_state(self) -> None:
        if self.session is not None:
            self._post(self.session.state_wire())

    def _on_event(self, msg: rules.PageMessage) -> None:
        if msg.type == "ready":
            self._send_state()
        elif msg.type == "message":
            data = msg.data
            self.app.dispatcher.post(lambda: self._on_command(data) if self else None)
        elif msg.type == "error":
            log.warning("edit preview page: %s", msg.data)

    def _on_command(self, data: Any) -> None:
        session = self.session
        cmd = parse_command(data)
        if cmd is None:
            log.warning("edit preview: message from the page refused: %r", data)
            return
        if session is None:
            return
        outcome = session.handle(cmd)
        if outcome is None:
            self._send_state()
        elif outcome == "cancel":
            self._finish(DECLINED)
        elif outcome == "apply":
            session.busy = True
            self._send_state()
            session.request.apply(session.selected())
        elif outcome == "refresh":
            request, why = session.request, session.stale or DECLINED
            self.session = None
            self._clear()
            request.cancel(why)
            if request.rerun is not None:
                request.rerun()
        elif isinstance(outcome, OpenAt):
            from untitled3000.core.textpos import Pos

            self.frame.open_at(outcome.path, Pos(max(0, outcome.line - 1), 0))
