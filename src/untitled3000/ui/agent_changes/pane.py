"""The "Agent changes" list: one web page (``data/webview/diff/agent_changes.html``, the
diff view's and the Edit Preview pane's CSS reused) in a
:class:`~untitled3000.ui.webview.page.WebPage`. A window has it in two places, each an
:class:`AgentChangesPane` showing the same state: **in the tab of a Claude Code terminal**
(the Terminal pane's bottom tabs *Console* | *Agent changes*; ``review.AgentReview.embed``)
— the place it is normally used — and as a bottom-dock AUI pane of its own (hidden by
default; the fallback for a project without a Claude Code terminal). A page is built the
first time its place is shown. The state lives in the wx-free
:class:`~untitled3000.core.agent_review.PaneModel` of the window's
:class:`~untitled3000.ui.agent_changes.review.AgentReview`; this class only connects it to
the page. Every message from the page is validated (``agent_review.parse_command``) and
handled after the web view's callback returns (``Dispatcher.post``)."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

import wx

from untitled3000.core import webview as rules
from untitled3000.core.paths import package_data_dir

if TYPE_CHECKING:
    from untitled3000.core.theme import Theme
    from untitled3000.ui.main_frame import MainFrame

log = logging.getLogger(__name__)

PANE = "agent_changes"


class AgentChangesPane(wx.Panel):
    def __init__(
        self,
        parent: wx.Window,
        frame: MainFrame,
        on_command: Callable[[Any, AgentChangesPane], None],
        *,
        visible: Callable[[], bool],
        label: str = "agent-changes",
    ) -> None:
        """``visible()``: this place is on screen now; ``on_command(data, self)``: a message
        from its page; ``label``: the page's host label (one per place)."""
        super().__init__(parent)
        from untitled3000.ui.webview.page import WebPage

        self.frame = frame
        self.app = frame.app
        self.on_command = on_command
        self.visible = visible
        self.state: dict[str, Any] | None = None
        self.page = WebPage(
            self,
            root=package_data_dir() / "webview" / "diff",
            entry="agent_changes.html",
            label=label,
            boot=self._boot,
            on_event=self._on_event,
            what="The Agent changes pane",
            key_frame=lambda: frame if frame else None,
        )
        sizer = wx.BoxSizer(wx.VERTICAL)
        sizer.Add(self.page, 1, wx.EXPAND)
        self.SetSizer(sizer)

    def shown(self) -> bool:
        return bool(self) and self.visible()

    def has_focus(self, focus: wx.Window | None) -> bool:
        return bool(self) and self.page.has_focus(focus)

    def ensure_built(self) -> None:
        self.page.ensure_built()

    def show_state(self, state: dict[str, Any]) -> None:
        self.state = state
        if not self or not self.page.built:
            return
        try:
            self.page.send(rules.encode_json(state, max_bytes=rules.MAX_POST_BYTES, what="state"))
        except (TypeError, ValueError) as e:
            log.warning("agent changes: state not sent: %s", e)

    def popup(self, items: list[tuple[str, Callable[[], None] | None]], x: int, y: int) -> None:
        menu = wx.Menu()
        for label, fn in items:
            if label == "-":
                menu.AppendSeparator()
                continue
            item = menu.Append(wx.ID_ANY, label)
            item.Enable(fn is not None)
            if fn is not None:
                menu.Bind(wx.EVT_MENU, lambda _e, f=fn: f(), item)
        self.PopupMenu(menu, self.page.ScreenToClient(self.page.ClientToScreen((x, y))))
        menu.Destroy()

    # -- page -------------------------------------------------------------------------------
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

    def _on_event(self, msg: rules.PageMessage) -> None:
        if msg.type == "ready":
            if self.state is not None:
                self.show_state(self.state)
        elif msg.type == "message":
            data = msg.data
            self.app.dispatcher.post(lambda: self.on_command(data, self) if self else None)
        elif msg.type == "error":
            log.warning("agent changes page: %s", msg.data)
