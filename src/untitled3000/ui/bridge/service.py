r"""The window's Claude Code bridge service (``frame.ext.get("claude_bridge")``).

* **Lifecycle** — listens to the window's ``TargetRegistry``: the first Claude Code target
  of a project starts that project's :class:`~untitled3000.services.claude_bridge.server.
  Bridge` (one per workspace, shared by its terminals), an endpoint per target environment
  (placement: ``services/claude_bridge/placement.py``); the target is completed with
  ``with_bridge`` (synchronously inside ``add`` when the placement is known — Windows /
  Linux / macOS, a WSL distribution probed before — else as soon as the WSL probe is
  done). The terminal spawns ``claude`` once ``registry.get(id).bridge`` is set. The last
  target of a project gone → its bridge stops (connections closed, lock files removed).
* **Tools** — answered from the editor by :class:`~untitled3000.ui.bridge.tools.EditorTools`
  and the diff tabs (:mod:`untitled3000.ui.bridge.diff`).
* **Notifications** — ``selection_changed`` for the project shown (polled every
  :data:`SELECTION_POLL` s while a client is connected, sent once it is stable), and
  :meth:`ClaudeBridgeService.at_mention` (queued until the target's ``claude`` connected).
* **Status** — a "Claude: connected / waiting" field (added on the first bridge).

Heavy modules (the server, websockets, the diff tab) are imported on first use only.
"""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from untitled3000.core.claude_target import ClaudeTarget, TargetRegistry
from untitled3000.core.paths import path_key

if TYPE_CHECKING:
    from untitled3000.services.claude_bridge.placement import Placer
    from untitled3000.services.claude_bridge.server import (
        Bridge,
        ClientInfo,
        Endpoint,
        ToolCall,
        ToolReply,
    )
    from untitled3000.ui.bridge.diff import DiffController, DiffPage
    from untitled3000.ui.bridge.tools import EditorTools
    from untitled3000.ui.editor.view import EditorView
    from untitled3000.ui.main_frame import MainFrame

log = logging.getLogger(__name__)

STATUS_FIELD = "claude"
SELECTION_POLL = 0.15  # seconds between selection checks while a client is connected
MENTION_TTL = 60.0  # seconds a queued at-mention waits for its claude to connect
MAX_SELECTION_TEXT = 1_000_000  # characters of selected text sent with selection_changed

type MentionStatus = Literal["sent", "queued", "no_bridge"]


@dataclass
class _Mention:
    path: Path
    line_start: int | None
    line_end: int | None
    queued_at: float = field(default_factory=time.monotonic)


@dataclass(frozen=True, slots=True)
class HostSelection:
    """A selection in the editor (host paths; mapped per endpoint when sent)."""

    path: Path | None  # None: an untitled buffer (``name`` is its tab title)
    name: str
    text: str
    start: tuple[int, int]  # (line, UTF-16 character)
    end: tuple[int, int]


class ClaudeBridgeService:
    def __init__(self, frame: MainFrame, registry: TargetRegistry) -> None:
        self.frame = frame
        self.registry = registry
        self.bridges: dict[str, Bridge] = {}
        self.failures: dict[str, str] = {}  # terminal id → why its claude cannot connect
        self._placer: Placer | None = None
        self._tools: EditorTools | None = None
        self._diffs: DiffController | None = None
        self._status_field: Any = None
        self._timer: Any = None
        self._last_seen: tuple[Any, ...] | None = None
        self._last_sent: dict[str, tuple[Any, ...]] = {}  # bridge key → selection state sent
        self.latest: dict[str, HostSelection] = {}  # bridge key → last selection sent
        self._mentions: dict[tuple[str, str], list[_Mention]] = {}  # (bridge, endpoint)
        self._closed = False
        self._sub = registry.on_change(self._targets_changed)

    # -- configuration ------------------------------------------------------------------
    @property
    def placer(self) -> Placer:
        """Where endpoints listen / announce themselves (replaceable: WSL detection)."""
        if self._placer is None:
            from untitled3000.services.claude_bridge.placement import DefaultPlacer

            self._placer = DefaultPlacer()
        return self._placer

    @placer.setter
    def placer(self, placer: Placer) -> None:
        self._placer = placer

    @property
    def tools(self) -> EditorTools:
        if self._tools is None:
            from untitled3000.ui.bridge.tools import EditorTools

            self._tools = EditorTools(self.frame, self)
        return self._tools

    @property
    def diffs(self) -> DiffController:
        if self._diffs is None:
            from untitled3000.ui.bridge.diff import DiffController

            self._diffs = DiffController(self.frame, self)
        return self._diffs

    # -- targets ------------------------------------------------------------------------
    def _targets_changed(self, old: ClaudeTarget | None, new: ClaudeTarget | None) -> None:
        if self._closed:
            return
        if new is None:
            if old is not None:
                self._target_removed(old)
            return
        if new.bridge is None and (old is None or old.bridge is None):
            self._place(new)

    def _place(self, target: ClaudeTarget) -> None:
        from untitled3000.services.claude_bridge.placement import PlacementError

        try:
            placement = self.placer.place_now(target)
        except PlacementError as e:
            self._placement_failed(target, e)
            return
        if placement is not None:
            self._attach(target, placement)
            return
        from untitled3000.core.async_bridge import run_async

        app = self.frame.app

        def placed(p: Any) -> None:
            current = self.registry.get(target.terminal_id)
            if self._closed or current is None or current.bridge is not None:
                return
            self._attach(current, p)

        run_async(
            app.runtime,
            app.dispatcher,
            self.placer.place(target),
            on_done=placed,
            on_error=lambda e: self._placement_failed(target, e),
        )

    def _placement_failed(self, target: ClaudeTarget, exc: BaseException) -> None:
        if self.registry.get(target.terminal_id) is None:
            return
        reason = str(exc) or type(exc).__name__
        self.failures[target.terminal_id] = reason
        log.warning("Claude Code bridge for %s: %s", target.project_root, reason)
        if self.frame:
            self.frame.set_status_message(f"Claude Code cannot reach the editor: {reason}", 10)
        self._update_status()

    def _attach(self, target: ClaudeTarget, placement: Any) -> None:
        key = path_key(target.project_root)
        bridge = self.bridges.get(key)
        if bridge is None:
            bridge = self._new_bridge(target.project_root)
            self.bridges[key] = bridge
        try:
            ep = bridge.open_endpoint(placement, target)
        except OSError as e:
            self._placement_failed(target, e)
            return
        self.failures.pop(target.terminal_id, None)
        self.registry.update(target.with_bridge(bridge.bridge_endpoint(ep), ep.lock_path))
        self._ensure_status_field()
        self._update_status()

    def _new_bridge(self, root: Path, *, token: str | None = None) -> Bridge:
        from untitled3000 import __version__
        from untitled3000.platform import pid_alive
        from untitled3000.services.claude_bridge.server import Bridge

        app = self.frame.app
        return Bridge(
            app.runtime,
            app.dispatcher,
            self,
            project_root=root,
            editor_pid=os.getpid(),
            server_version=__version__,
            token=token,
            alive=pid_alive,
        )

    def _target_removed(self, target: ClaudeTarget) -> None:
        self.failures.pop(target.terminal_id, None)
        key = path_key(target.project_root)
        bridge = self.bridges.get(key)
        if bridge is None:
            return
        for ep_key in bridge.release(target.terminal_id):
            self._mentions.pop((key, ep_key), None)
        if not bridge.endpoints:
            self.bridges.pop(key, None)
            bridge.stop()
            self.latest.pop(key, None)
            self._last_sent.pop(key, None)
            if self._diffs is not None:
                self._diffs.bridge_stopped(bridge)
        self._update_status()
        self._sync_timer()

    # -- BridgeHost (GUI thread) --------------------------------------------------------
    def call_tool(self, bridge: Bridge, call: ToolCall, reply: ToolReply) -> None:
        if self._closed or not self.frame:
            from untitled3000.services.claude_bridge.protocol import ToolError

            reply(ToolError("the editor window is closing"))
            return
        self.tools.dispatch(bridge, call, reply)

    def clients_changed(self, bridge: Bridge) -> None:
        self._flush_mentions(bridge)
        self._update_status()
        self._sync_timer()

    def client_gone(self, bridge: Bridge, client: ClientInfo) -> None:
        if self._diffs is not None:
            self._diffs.client_gone(bridge, client)

    # -- queries ------------------------------------------------------------------------
    def bridge_of(self, root: Path | None) -> Bridge | None:
        return self.bridges.get(path_key(root)) if root is not None else None

    def current_bridge(self) -> Bridge | None:
        return self.bridge_of(self.frame.project_root)

    def bridge_key(self, bridge: Bridge) -> str:
        return path_key(bridge.project_root)

    def is_shown(self, bridge: Bridge) -> bool:
        return self.current_bridge() is bridge

    def connected_here(self) -> bool:
        bridge = self.current_bridge()
        return bridge is not None and bridge.connected

    def active_diff(self) -> DiffPage | None:
        if self._diffs is None:
            return None
        return self._diffs.active_page()

    # -- at-mentions --------------------------------------------------------------------
    def at_mention(
        self,
        target: ClaudeTarget,
        path: str | os.PathLike[str],
        line_start: int | None = None,
        line_end: int | None = None,
    ) -> MentionStatus:
        """Add ``path`` (0-based lines ``line_start``..``line_end``, the last one included;
        none = the whole file) to the context of ``target``'s Claude Code — shown as
        ``@path#L…`` in its prompt; the user still sends the prompt. ``queued`` until that
        ``claude`` has connected (dropped after :data:`MENTION_TTL` s); ``no_bridge`` when
        the target has no bridge (not a Claude Code target, or it cannot reach us)."""
        bridge = self.bridge_of(target.project_root)
        current = self.registry.get(target.terminal_id) or target
        if bridge is None or current.bridge is None:
            return "no_bridge"
        ep = next((e for e in bridge.endpoints.values() if target.terminal_id in e.targets), None)
        if ep is None:
            return "no_bridge"
        m = _Mention(Path(path), line_start, line_end)
        if any(c.endpoint == ep.key and c.initialized for c in bridge.clients()):
            self._send_mentions(bridge, ep, [m])
            return "sent"
        self._mentions.setdefault((self.bridge_key(bridge), ep.key), []).append(m)
        return "queued"

    def _flush_mentions(self, bridge: Bridge) -> None:
        key = self.bridge_key(bridge)
        now = time.monotonic()
        for ep in bridge.endpoints.values():
            queued = self._mentions.get((key, ep.key))
            if not queued:
                continue
            if not any(c.endpoint == ep.key and c.initialized for c in bridge.clients()):
                continue
            del self._mentions[(key, ep.key)]
            fresh = [m for m in queued if now - m.queued_at <= MENTION_TTL]
            self._send_mentions(bridge, ep, fresh)

    def _send_mentions(self, bridge: Bridge, ep: Endpoint, mentions: list[_Mention]) -> None:
        from untitled3000.core.claude_target import PathNotMappable
        from untitled3000.services.claude_bridge import protocol as P

        def build(e: Endpoint, m: _Mention) -> str | None:
            if e is not ep:
                return None
            try:
                return P.at_mentioned(e.mapper.to_target(m.path), m.line_start, m.line_end)
            except PathNotMappable:
                return None

        for m in mentions:
            bridge.broadcast(lambda e, m=m: build(e, m))

    def mention_view(self, view: EditorView) -> None:
        """``claude.mention_selection``: the selected lines of ``view`` → the project's
        newest Claude Code target."""
        path = view.buffer.path
        frame = self.frame
        if path is None:
            frame.set_status_message("Save the file first: Claude Code needs a file to mention")
            return
        targets = self.registry.for_project(frame.project_root)
        if not targets:
            frame.set_status_message("No Claude Code is running for this project")
            return
        a, b = view.GetSelectionStart(), view.GetSelectionEnd()
        first, last = view.LineFromPosition(a), view.LineFromPosition(b)
        if last > first and b == view.PositionFromLine(last):
            last -= 1  # a selection ending at a line start does not include that line
        status = self.at_mention(targets[-1], path, first, last)
        lines = f"line {first + 1}" if first == last else f"lines {first + 1}-{last + 1}"
        if status == "sent":
            frame.set_status_message(f"Added {path.name} {lines} to Claude Code's context")
        elif status == "queued":
            frame.set_status_message(
                f"{path.name} {lines} will be added once Claude Code is connected"
            )
        else:
            frame.set_status_message("Claude Code is not connected to this project")

    # -- selection tracking -------------------------------------------------------------
    def _sync_timer(self) -> None:
        want = not self._closed and any(b.connected for b in self.bridges.values())
        if want and self._timer is None:
            import wx

            self._timer = wx.Timer()
            self._timer.Bind(wx.EVT_TIMER, lambda e: self.poll_selection())
            self._timer.Start(int(SELECTION_POLL * 1000))
        elif not want and self._timer is not None:
            self._timer.Stop()
            self._timer = None
            self._last_seen = None

    def current_selection(self, view: EditorView | None = None) -> HostSelection | None:
        """The active editor's selection (or caret) as Claude Code sees selections."""
        from untitled3000.core.positions import from_utf8

        view = view if view is not None else self.frame.active_view()
        if view is None:
            return None
        a, b = view.GetSelectionStart(), view.GetSelectionEnd()

        def lc(pos: int) -> tuple[int, int]:
            line = view.LineFromPosition(pos)
            start = view.PositionFromLine(line)
            text = view.GetTextRange(start, view.GetLineEndPosition(line))
            return line, from_utf8(text, pos - start, "utf-16")

        text = view.GetTextRange(a, b) if b > a else ""
        if len(text) > MAX_SELECTION_TEXT:
            text = text[:MAX_SELECTION_TEXT]
        return HostSelection(view.buffer.path, view.buffer.display_name, text, lc(a), lc(b))

    def poll_selection(self) -> None:
        """Timer tick: send ``selection_changed`` once the selection stopped changing."""
        frame = self.frame
        if self._closed or not frame:
            return
        bridge = self.current_bridge()
        if bridge is None or not bridge.connected:
            self._last_seen = None
            return
        view = frame.active_view()
        if view is None or view.buffer.path is None:
            return
        state = (
            view.buffer.id,
            view.buffer.path,
            view.GetSelectionStart(),
            view.GetSelectionEnd(),
            view.change_counter,
        )
        seen, self._last_seen = self._last_seen, state
        key = self.bridge_key(bridge)
        if state != seen or self._last_sent.get(key) == state:
            return  # still changing (wait for the next tick) or already sent
        sel = self.current_selection(view)
        if sel is None:
            return
        self._last_sent[key] = state
        self.send_selection(bridge, sel)

    def send_selection(self, bridge: Bridge, sel: HostSelection) -> None:
        from untitled3000.core.claude_target import PathNotMappable
        from untitled3000.services.claude_bridge import protocol as P

        self.latest[self.bridge_key(bridge)] = sel

        def build(ep: Endpoint) -> str | None:
            try:
                payload = self.selection_payload(ep.mapper.to_target, sel)
            except PathNotMappable:
                return None
            return P.selection_changed(payload)

        bridge.broadcast(build)

    @staticmethod
    def selection_payload(to_target: Callable[[Path], str], sel: HostSelection) -> dict[str, Any]:
        from untitled3000.services.claude_bridge import protocol as P

        path = to_target(sel.path) if sel.path is not None else sel.name
        return P.selection_payload(text=sel.text, file_path=path, start=sel.start, end=sel.end)

    # -- commands -----------------------------------------------------------------------
    def status_text(self) -> str:
        bridge = self.current_bridge()
        root = self.frame.project_root
        if bridge is None:
            if root is not None and any(
                path_key(t.project_root) == path_key(root) and t.terminal_id in self.failures
                for t in self.registry.all()
            ):
                return "Claude: unreachable"
            return ""
        clients = [c for c in bridge.clients() if c.initialized or c.name]
        if not clients:
            return "Claude: waiting"
        return "Claude: connected" if len(clients) == 1 else f"Claude: {len(clients)} connected"

    def _ensure_status_field(self) -> None:
        if self._status_field is not None or not self.frame:
            return
        from untitled3000.ui.extensions import StatusField

        self._status_field = self.frame.ext.add_status_field(
            StatusField(
                STATUS_FIELD,
                150,
                order=40,
                collapse_when_empty=True,
                menu=lambda: [
                    ("Bridge Status…", "claude.show_status"),
                    ("Restart Bridge", "claude.restart_bridge"),
                    ("Close All Diff Tabs", "claude.close_all_diffs"),
                ],
            )
        )

    def _update_status(self) -> None:
        if self._status_field is None or not self.frame or self._closed:
            return
        self.frame.ext.status.set(STATUS_FIELD, self.status_text())

    def workspace_shown(self) -> None:
        self._last_seen = None
        self._update_status()

    def status_report(self) -> str:
        """The text of ``claude.show_status``."""
        lines: list[str] = []
        if not self.bridges:
            lines.append("No Claude Code bridge is running in this window.")
            lines.append("It starts with the first Claude Code terminal of a project.")
        for bridge in self.bridges.values():
            lines.append(f"Project: {bridge.project_root}")
            for ep in bridge.endpoints.values():
                p = ep.placement
                lines.append(f"  {p.key}: listening on {p.bind_host}:{ep.port}")
                if p.connect_host != p.bind_host:
                    lines.append(f"    Claude Code connects to {p.connect_host}")
                lines.append(f"    lock file: {ep.lock_path}")
                clients = [c for c in bridge.clients() if c.endpoint == ep.key]
                if not clients:
                    lines.append("    no Claude Code connected (waiting)")
                for c in clients:
                    who = f"{c.name or 'client'} {c.version}".strip()
                    pid = f", pid {c.pid}" if c.pid is not None else ""
                    lines.append(f"    connected: {who}{pid}")
            lines.append("")
        for tid, reason in self.failures.items():
            lines.append(f"Terminal {tid}: Claude Code cannot reach the editor — {reason}")
        return "\n".join(lines).rstrip() + "\n"

    def show_status(self) -> None:
        import wx

        wx.MessageBox(
            self.status_report(), "Claude Code Bridge", wx.OK | wx.ICON_INFORMATION, self.frame
        )

    def restart_bridge(self) -> None:
        """Rebind the current project's endpoints on their ports (same token), rewrite the
        lock files; connected sessions are dropped and reconnect."""
        bridge = self.current_bridge()
        if bridge is None:
            self.frame.set_status_message("No Claude Code bridge runs for this project")
            return
        from untitled3000.core.async_bridge import run_async

        key = self.bridge_key(bridge)
        old = {k: (ep.placement, ep.port, set(ep.targets)) for k, ep in bridge.endpoints.items()}
        app = self.frame.app

        def reopen(_: Any) -> None:
            if self._closed or self.bridges.get(key) is not bridge:
                return
            fresh = self._new_bridge(bridge.project_root, token=bridge.token)
            self.bridges[key] = fresh
            if self._diffs is not None:
                self._diffs.bridge_stopped(bridge)
            for placement, port, tids in old.values():
                targets = [t for tid in tids if (t := self.registry.get(tid)) is not None]
                if not targets:
                    continue
                try:
                    ep = fresh.open_endpoint(placement, targets[0], port=port)
                except OSError as e:
                    self._placement_failed(targets[0], e)
                    continue
                for t in targets:
                    ep.targets.add(t.terminal_id)
                    self.registry.update(t.with_bridge(fresh.bridge_endpoint(ep), ep.lock_path))
            if not fresh.endpoints:
                self.bridges.pop(key, None)
            self._update_status()
            self.frame.set_status_message("Claude Code bridge restarted")

        async def stopped() -> None:
            import asyncio

            await asyncio.wrap_future(bridge.stop())

        run_async(app.runtime, app.dispatcher, stopped(), on_done=reopen, on_error=reopen)

    def accept_active_diff(self) -> None:
        page = self.active_diff()
        if page is not None:
            self.diffs.accept(page.session)

    def reject_active_diff(self) -> None:
        page = self.active_diff()
        if page is not None:
            self.diffs.reject(page.session)

    def close_all_diffs(self) -> None:
        if self._diffs is None:
            return
        n = self._diffs.close_all(None)
        self.frame.set_status_message(f"Closed {n} Claude Code diff tab{'s' if n != 1 else ''}")

    def apply_theme(self, theme: Any) -> None:
        if self._diffs is not None:
            self._diffs.apply_theme(theme)

    def close(self) -> None:
        """The window is closing: reject open diffs, stop every bridge."""
        if self._closed:
            return
        if self._diffs is not None:
            self._diffs.close_all(None, destroying=True)
        self._closed = True
        self._sub.dispose()
        if self._timer is not None:
            self._timer.Stop()
            self._timer = None
        for bridge in list(self.bridges.values()):
            bridge.stop()
        self.bridges.clear()
