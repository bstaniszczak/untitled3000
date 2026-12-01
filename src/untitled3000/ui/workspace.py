"""Workspace = what a window shows for one project (or the scratch session): tabs with
carets/scroll/folds, unsaved buffers (hot exit) and side bar state.

* :func:`capture` turns the window into a core ``Session`` + dirty buffer texts and their undo
  histories (GUI thread); restored tabs not built yet (``ui/lazy_tabs.py``) are written back
  unchanged. Tab groups of a split editor area are saved with their layout.
* :func:`restore` rebuilds tabs (and tab groups) from a saved session: every tab appears at
  once as a light placeholder, only the shown ones are loaded (asynchronously) — no
  file-system call on the GUI thread (docs/dev/sessions.md).
* :class:`WorkspaceManager` saves sessions (async autosave, sync on close), restores the last
  project at startup and switches projects.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

import wx
import wx.stc as stc

from untitled3000.core import startup_trace as trace
from untitled3000.core.async_bridge import run_async
from untitled3000.core.buffer import Buffer
from untitled3000.core.paths import normalize_path, path_key
from untitled3000.core.session import (
    GroupState,
    LayoutState,
    Session,
    SessionStore,
    SidebarState,
    ViewState,
    session_key,
)
from untitled3000.core.textfile import TextFormat
from untitled3000.core.undo_journal import JournalSnapshot
from untitled3000.core.view_state import keep_plugins

if TYPE_CHECKING:
    from untitled3000.ui.editor.view import EditorView
    from untitled3000.ui.main_frame import MainFrame

log = logging.getLogger(__name__)

DirtyBuffers = dict[str, tuple[str, TextFormat]]
Histories = dict[str, JournalSnapshot]


def _buffer_id(view: EditorView) -> str:
    return view.buffer.session_id


def _view_state(
    view: EditorView, *, discard: bool = False
) -> tuple[ViewState, tuple[str, TextFormat] | None]:
    """``discard``: the user chose not to save this tab's changes — no text is kept."""
    b = view.buffer
    folded = (
        [
            line
            for line in range(view.GetLineCount())
            if view.GetFoldLevel(line) & stc.STC_FOLDLEVELHEADERFLAG
            and not view.GetFoldExpanded(line)
        ]
        if view.GetLineCount() < 200_000
        else []
    )
    unsaved = not discard and (view.dirty or (b.is_untitled and view.GetLength() > 0))
    # an empty untitled tab is kept too while a plugin keeps state for it (a SQL console)
    keep_text = unsaved or (not discard and b.is_untitled and bool(b.plugin_state))
    page = getattr(view, "page", None)
    state = ViewState(
        path=b.path,
        untitled_id=None if b.path else str(b.untitled_index),
        display_name=b.display_name,
        syntax=b.syntax,
        encoding=b.fmt.encoding,
        eol=b.fmt.eol,
        bom=b.fmt.bom,
        selections=view.selections(),
        first_visible_line=view.DocLineFromVisible(view.GetFirstVisibleLine()),
        folded_lines=folded,
        dirty=unsaved,
        buffer_id=_buffer_id(view) if keep_text else None,
        disk_mtime_ns=b.disk_mtime_ns,
        disk_size=b.disk_size,
        preview=page.previews.session_state() if page is not None else None,
        preview_only=b.preview_only,
        plugin_state=dict(b.plugin_state),
    )
    return state, ((view.GetText(), b.fmt) if keep_text else None)


def capture(
    frame: MainFrame, discard: frozenset[str] = frozenset()
) -> tuple[Session, DirtyBuffers, Histories]:
    """The shown workspace as a session. ``discard``: ``Buffer.session_id`` of tabs whose
    changes the user chose not to save (file tabs are kept clean, untitled ones dropped)."""
    from untitled3000.ui.editor.page import EditorPage
    from untitled3000.ui.lazy_tabs import TabPlaceholder

    buffers: DirtyBuffers = {}
    histories: Histories = {}
    nb = frame.notebook
    groups: list[GroupState] = []
    kept: list[int] = []  # ids of the tab groups saved (a group of only docs tabs is not)
    active_group = 0
    for gid, pages in zip(nb.group_ids(), nb.groups(), strict=True):
        tabs: list[ViewState] = []
        selected = nb.group_selection(gid)
        active = 0
        for page in pages:
            if page is selected:
                active = len(tabs)
            if isinstance(page, TabPlaceholder):  # not built yet: its restored state, unchanged
                tabs.append(page.state)
                if page.text is not None and page.state.buffer_id:
                    buffers[page.state.buffer_id] = page.text
                    if page.history is not None:
                        histories[page.state.buffer_id] = page.history
                continue
            if not isinstance(page, EditorPage):
                continue  # documentation viewer
            view = page.view
            dropped = view.buffer.session_id in discard
            if dropped and view.buffer.is_untitled:
                continue
            state, text = _view_state(view, discard=dropped)
            tabs.append(state)
            if text is not None and state.buffer_id:
                buffers[state.buffer_id] = text
                history = view.history_snapshot()
                if history is not None:
                    histories[state.buffer_id] = history
        if not tabs:
            continue
        if gid == nb.active_group():
            active_group = len(groups)
        groups.append(GroupState(tabs, min(active, len(tabs) - 1)))
        kept.append(gid)
    tree, orientation, ratios = nb.layout_snapshot(kept)
    sidebar = SidebarState()
    sidebar.visible = frame.panes.is_shown("files")
    sb = frame.sidebar
    if sb is not None:
        sidebar.expanded = sb.expanded_relative()
    misc: dict[str, Any] = {"pane_layout": frame.panes.save()}  # AUI perspective, per project
    if tree is not None:
        misc["tab_layout"] = tree  # nested splits of the tab groups (core/tab_layout.py)
    debug = getattr(frame, "debug", None)
    if debug is not None:
        misc["debug"] = debug.capture()  # breakpoints, watches, last launch configuration
    plugins = getattr(frame.app, "plugins", None)
    if plugins is not None and plugins.ui.web_states:
        misc["web_panes"] = plugins.ui.web_session()  # plugin web panes' states (API 1.2.0)
    trees = plugins.ui.tree_session(frame) if plugins is not None else None
    if trees:
        misc["tree_views"] = trees  # plugin tree views' states in this window (API 1.3.0)
    session = Session(
        project_root=frame.project_root,
        groups=groups or [GroupState()],
        active_group=active_group,
        layout=LayoutState(orientation, ratios),
        sidebar=sidebar,
        misc=misc,
    )
    return session, buffers, histories


def apply_view_state(view: EditorView, state: ViewState) -> None:
    """Carets, folds and scroll for a freshly loaded view (positions are clamped)."""
    n = view.GetLength()
    if state.folded_lines:
        last = min(max(state.folded_lines) + 1, view.GetLineCount() - 1)
        view.Colourise(0, view.PositionFromLine(last))  # fold levels need lexing
        for line in sorted(state.folded_lines, reverse=True):
            if (
                line < view.GetLineCount()
                and view.GetFoldExpanded(line)
                and (view.GetFoldLevel(line) & stc.STC_FOLDLEVELHEADERFLAG)
            ):
                view.ToggleFold(line)
    sels = [(min(a, n), min(c, n)) for a, c in state.selections] or [(0, 0)]
    view.set_selections(sels)
    view.SetFirstVisibleLine(
        view.VisibleFromDocLine(min(state.first_visible_line, view.GetLineCount() - 1))
    )
    page = getattr(view, "page", None)
    if state.preview is not None and page is not None:
        page.previews.restore(state.preview)  # layout, sash, … of the tab's preview


def restore(
    frame: MainFrame,
    session: Session,
    buffers: DirtyBuffers,
    histories: Histories | None = None,
) -> None:
    groups = session.groups or [GroupState()]
    active_group = min(max(session.active_group, 0), len(groups) - 1)
    histories = histories or {}
    debug = getattr(frame, "debug", None)
    if debug is not None:  # before the tabs: their breakpoint markers come from it
        debug.restore_state(session.project_root, session.misc.get("debug"))
    plugins = getattr(frame.app, "plugins", None)
    if plugins is not None:
        plugins.ui.restore_web_session(session.misc.get("web_panes"))
        plugins.ui.restore_tree_session(frame, session.misc.get("tree_views"))
    lazy = frame.lazy
    nb = frame.notebook
    shown: dict[int, Any] = {}  # group index → its placeholder to show
    seen: set[str] = set()
    # one batch, no repaint per tab; placeholders only (no editor, no stat, no read)
    frame._bulk = True
    nb.Freeze()
    try:
        with trace.span("restore_placeholders"):
            # the saved tab groups (an editor area with tabs already keeps its single group)
            layout = session.layout
            gids = nb.prepare_groups(
                len(groups), session.misc.get("tab_layout"), layout.orientation, layout.ratios
            )
            known = plugins.knows_plugin if plugins is not None else None
            for gi, group in enumerate(groups):
                wanted = group.tabs[min(group.active, len(group.tabs) - 1)] if group.tabs else None
                for state in group.tabs:
                    if state.plugin_state and known is not None:  # not of uninstalled plugins
                        state.plugin_state = keep_plugins(state.plugin_state, known)
                    text = buffers.get(state.buffer_id or "")
                    if text is None and state.path is None:
                        continue  # an empty untitled tab
                    if state.path is not None:
                        key = path_key(state.path)
                        if key in seen or frame.find_view(state.path) is not None:
                            continue
                        seen.add(key)
                    ph = lazy.add(
                        state,
                        text=text,
                        history=histories.get(state.buffer_id or ""),
                        group=gids[gi],
                    )
                    if state is wanted or gi not in shown:
                        shown[gi] = ph
            nb.prune_empty_groups()  # e.g. a group whose files were all open already
            for ph in shown.values():
                nb.select_in_group(ph)
            active = shown.get(active_group) or next(iter(shown.values()), None)
            if active is not None:
                nb.SetSelection(nb.GetPageIndex(active))
    finally:
        nb.Thaw()
        frame._bulk = False
    trace.mark("restore_tabs_requested")
    layout = session.misc.get("pane_layout")
    if session.project_root is None and frame.panes.global_default:
        layout = None  # the no-project window shows (and edits) the global default layout
    frame.panes.load(layout if isinstance(layout, str) else None)
    keeper = getattr(frame, "layout_keeper", None)
    if keeper is not None:
        keeper.baseline()
    frame.opener.expand_when_ready(session.project_root, session.sidebar.expanded)
    with trace.span("restore_after_layout"):
        frame.after_layout_change()
    lazy.after_restore()  # load the active tab, then the hot-exit buffers


class WorkspaceManager:
    def __init__(self, frame: MainFrame, store: SessionStore) -> None:
        self.frame = frame
        self.store = store
        self._saving = False
        self._pending: list[concurrent.futures.Future[None]] = []  # background saves
        self._timer = wx.Timer(frame)
        frame.Bind(wx.EVT_TIMER, self._on_timer, self._timer)

    def start_autosave(self, seconds: float) -> None:
        if seconds > 0:
            self._timer.Start(int(seconds * 1000))
        else:
            self._timer.Stop()

    def _on_timer(self, _evt: wx.TimerEvent) -> None:
        self.save_async()

    # -- saving -------------------------------------------------------------------------------
    def hot_exit(self) -> bool:
        """Whether unsaved tabs survive closing in the session (``session.hot_exit``; never
        in an editor started separately — ``--new-instance``)."""
        app = self.frame.app
        if getattr(app, "separate_instance", False):
            return False
        return bool(app.settings.get("session.hot_exit", True))

    def save_async(self, then: Callable[[BaseException | None], None] | None = None) -> bool:
        """Save the shown workspace in the background; ``then(error | None)`` runs on the
        GUI thread when done. False (and no ``then``) when a save is still running."""
        if self._saving:
            return False
        session, buffers, histories = capture(self.frame)
        self._saving = True
        store = self.store

        async def work() -> None:
            await asyncio.get_running_loop().run_in_executor(
                None, store.save, session, buffers, histories
            )

        def done(_: None) -> None:
            self._saving = False
            if then is not None:
                then(None)

        def failed(exc: BaseException) -> None:
            self._saving = False
            log.warning("session autosave failed: %s", exc)
            if then is not None:
                then(exc)

        app = self.frame.app
        fut = run_async(app.runtime, app.dispatcher, work(), on_done=done, on_error=failed)
        self._pending = [f for f in self._pending if not f.done()] + [fut]
        return True

    def save_sync(self, discard: frozenset[str] = frozenset()) -> bool:
        """Save the shown workspace now; shows the error and returns False on failure."""
        error = self.try_save_sync(discard)
        if error is not None:
            self.frame.show_error(f"Could not save the session: {error}")
        return error is None

    def try_save_sync(self, discard: frozenset[str] = frozenset()) -> Exception | None:
        """Save the shown workspace now (``discard``: see :func:`capture`); the error."""
        session, buffers, histories = capture(self.frame, discard)
        try:
            self.store.save(session, buffers, histories)
        except (OSError, ValueError) as e:
            return e
        return None

    def finish_saves(self, timeout: float = 5.0) -> None:
        """Closing: wait for the background saves still running (a project switched away
        from just before) and run their completions, so :meth:`unsaved_parked` knows."""
        deadline = time.monotonic() + timeout
        for fut in self._pending:
            with contextlib.suppress(Exception):
                fut.result(max(0.0, deadline - time.monotonic()))
        self._pending.clear()
        self.frame.app.dispatcher.run_pending()

    def unsaved_parked(self, *, all_dirty: bool) -> list[tuple[WarmWorkspace, EditorView]]:
        """Tabs of parked projects whose changes are not safe on disk: with
        ``all_dirty`` every modified tab (no hot exit), otherwise the modified tabs of
        projects whose session could not be saved."""
        out: list[tuple[WarmWorkspace, EditorView]] = []
        for ws in self.warm.values():
            if not all_dirty and ws.session_saved:
                continue
            nb = ws.notebook
            if nb is None:
                continue
            for i in range(nb.GetPageCount()):
                view = getattr(nb.GetPage(i), "view", None)
                if view is not None and view.dirty:
                    out.append((ws, view))
        return out

    def forget_parked(self, views: list[tuple[WarmWorkspace, EditorView]]) -> None:
        """The user chose not to save these parked tabs: drop their text from the
        projects' saved sessions too (else it would come back on the next start)."""
        by_root: dict[str, tuple[Path | None, list[str]]] = {}
        for ws, view in views:
            view.SetSavePoint()
            by_root.setdefault(_wkey(ws.root), (ws.root, []))[1].append(view.buffer.session_id)
        for root, ids in by_root.values():
            try:
                self.store.forget_buffers(root, ids)
            except OSError as e:
                log.warning("could not drop discarded buffers from the session: %s", e)

    # -- loading / switching ------------------------------------------------------------------
    def load(self, root: Path | None) -> None:
        """Show ``root`` (or the scratch session) with its saved tabs."""
        frame = self.frame
        if root is not None:
            with trace.span("open_folder_sync"):
                frame.open_folder(root, restore=False)
        with trace.span("session_load"):
            session, buffers = self.store.load(root)
        histories: Histories = {}
        for bid, (text, _fmt) in buffers.items():
            history = self.store.load_history(root, bid, text)
            if history is not None:
                histories[bid] = history
        with trace.span("restore_sync"):
            restore(frame, session, buffers, histories)
        frame.ext.workspace_shown(frame.project_root, warm=False)

    def switch(self, root: Path | None) -> None:
        """Save the current workspace (incl. unsaved buffers) and show another one.

        The workspace we leave stays *warm* (its tabs and file tree are detached, not
        destroyed) for the last ``projects.keep_warm`` projects, so switching back is instant.
        A workspace a subsystem keeps alive (workspace hooks: a live terminal process) is
        always parked and never freed, whatever ``keep_warm`` says (ARCHITECTURE §7).
        """
        frame = self.frame
        target = normalize_path(root) if root is not None else None
        if target == frame.project_root:
            return
        # on disk for crash safety (state is captured synchronously, written in the
        # background); if an autosave is still running, write synchronously so the
        # workspace we leave is never skipped. The workspace is parked either way and
        # freed (keep_warm) only once its session is on disk: a failed save never loses
        # its unsaved tabs (they stay open in the background).
        result: dict[str, Any] = {}
        if self._saving:
            if not self.save_sync():
                return
            result["error"] = None
        else:
            self.save_async(lambda error: self._left_saved(result, error))
        parked = self._park_current()
        if "error" in result:
            parked.session_saved = result["error"] is None
        else:
            parked.session_saved = None  # until the background save is done
        result["ws"] = parked
        warm = self.warm.pop(_wkey(target), None)
        if warm is not None:
            frame.resume_workspace(target, warm)
            frame.ext.workspace_shown(target, warm=True)
        else:
            if target is None:
                frame.close_folder()
            self.load(target)
        self._evict()

    def _left_saved(self, result: dict[str, Any], error: BaseException | None) -> None:
        """The background save of a workspace we switched away from is done."""
        result["error"] = error
        ws: WarmWorkspace | None = result.get("ws")
        if ws is None:
            return
        ws.session_saved = error is None
        if error is None:
            self._evict()
        elif self.frame:
            name = ws.root.name if ws.root is not None else "the no-project window"
            self.frame.show_error(
                f"Could not save the session of {name}: {error}. Its tabs stay open in the "
                "background; you will be asked about their changes when the window closes."
            )

    # -- warm workspaces ----------------------------------------------------------------------
    @property
    def warm(self) -> dict[str, WarmWorkspace]:
        if not hasattr(self, "_warm"):
            self._warm: dict[str, WarmWorkspace] = {}
        return self._warm

    def _park_current(self) -> WarmWorkspace:
        frame = self.frame
        parked = frame.park_workspace()  # (resets frame.project_root → key from parked.root)
        key = _wkey(parked.root)
        self.warm.pop(key, None)
        self.warm[key] = parked  # most recently used last → eviction pops from the front
        frame.ext.workspace_parked(parked.root)
        return parked

    def _may_free(self, ws: WarmWorkspace) -> bool:
        """A parked workspace can be freed once its session is on disk — and, without hot
        exit, only when no tab has unsaved changes (they are asked about on closing)."""
        if not ws.session_saved:
            return False
        if self.hot_exit():
            return True
        return not any(getattr(p, "view", None) is not None and p.view.dirty for p in ws.pages)

    def _evict(self, keep: int | None = None) -> None:
        """Free the least recently used parked workspaces beyond ``keep`` (default:
        ``projects.keep_warm``); pinned ones (kept alive by a subsystem) and ones not safe
        to free yet (:meth:`_may_free`) neither count nor go."""
        if keep is None:
            keep = int(self.frame.app.settings.get("projects.keep_warm", 3))
        ext = self.frame.ext
        free = [
            k for k, ws in self.warm.items() if not ext.keeps_alive(ws.root) and self._may_free(ws)
        ]
        while len(free) > max(0, keep):
            ws = self.warm.pop(free.pop(0))
            self.frame.discard_workspace(ws)
            ext.workspace_discarded(ws.root)

    def warm_views(self) -> list[EditorView]:
        out: list[EditorView] = []
        for ws in self.warm.values():
            nb = ws.notebook
            for i in range(nb.GetPageCount()):
                view = getattr(nb.GetPage(i), "view", None)
                if view is not None:
                    out.append(view)
        return out

    def adopt_orphan_notebook(self, nb: Any) -> None:
        """Defensive: a non-empty notebook replaced without parking → keep it as scratch."""
        self.warm[_wkey(None) + "-orphan"] = WarmWorkspace(None, [], 0, None, "", nb)


@dataclass
class WarmWorkspace:
    """A project's live tabs and file tree, detached from the window while another project
    is shown."""

    root: Path | None
    pages: list[Any]  # EditorPage
    active: int
    sidebar: Any  # Sidebar | None
    layout: str
    notebook: Any = None  # the workspace's own AuiNotebook (hidden while parked)
    # its session is on disk: True / False (the save failed) / None (still saving)
    session_saved: bool | None = True
    # settings keys changed while parked: its pages are configured when shown again
    stale_keys: set[str] = field(default_factory=set)


def _wkey(root: Path | None) -> str:
    return session_key(root)


def restored_buffer(state: ViewState, fmt: TextFormat) -> Buffer:
    untitled = None
    if state.path is None and state.untitled_id and state.untitled_id.isdigit():
        untitled = int(state.untitled_id)
    buffer = Buffer(
        path=state.path,
        fmt=fmt,
        syntax=state.syntax,
        disk_mtime_ns=state.disk_mtime_ns,
        disk_size=state.disk_size,
        untitled_index=untitled,
    )
    # an untitled tab with its own title (a diff tab: "a.py (diff)") keeps it
    if buffer.path is None and state.display_name and state.display_name != buffer.display_name:
        buffer.title = state.display_name
    buffer.plugin_state = dict(state.plugin_state)
    return buffer
