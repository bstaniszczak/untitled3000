"""Per-window code review bridge: the window's project repository ↔ the app's
:class:`~.hub.ForgeHub`.

* Follows the git bridge's project repository (else the active tab's) with a light 1 s
  tick: opens its forge state when ``forge.status_bar`` is on or the Code Review pane is
  shown, reloads it when the checked-out branch changes and every ``forge.refresh_seconds``
  while the window is active. Nothing runs at startup; the service is imported on first
  use, every call runs on the AsyncRuntime loop.
* **Review threads in the editor** (``ui/forge/decor.py``): for tabs whose file is part of
  the current branch's pull / merge request, every thread is mapped onto the *buffer* text
  (``ForgeRepo.map_thread(text=…)``) and shown as an annotation below its line with a
  bubble in the symbols margin (click → the thread's actions). Anchor markers keep the
  lines right while typing. Resolved threads are hidden unless shown
  (``forge.show_resolved_threads`` / ``forge.toggle_resolved_threads``).
* The operations behind the ``forge.*`` commands and the pane: create (with the "Push and
  create?" question), checkout, ready / draft, merge, new comments on a line or a
  selection, replies, resolve, edit / delete, suggestions (one undo step), pending reviews
  (start / submit with a verdict / discard), GitLab un-approve.
* The status bar: the current branch's pull / merge request after the git branch
  (``MainFrame.set_review_status``), and the review requests waiting for me (``inbox``,
  ``ui/forge/inbox.py``: a counter of its own, the pane's waiting rows).
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import wx
import wx.stc as stc

from untitled3000.core.async_bridge import Cancellable, run_async
from untitled3000.ui.editor.styling import MARGIN_SYMBOLS
from untitled3000.ui.forge import LazyModule

if TYPE_CHECKING:
    from untitled3000.services.forge import (
        ChangedFile,
        ChangeRequest,
        Comment,
        CreateResult,
        DiffPosition,
        ForgeRepo,
        LineEdit,
        PendingReview,
        ReviewThread,
        ThreadLocation,
    )
    from untitled3000.ui.editor.view import EditorView
    from untitled3000.ui.forge import decor, dialogs, model
    from untitled3000.ui.forge.hub import ForgeHub, ForgeState
    from untitled3000.ui.forge.pane import ReviewPane
    from untitled3000.ui.main_frame import MainFrame

else:  # imported on first use (startup budget); tests patch the real modules
    decor = LazyModule("untitled3000.ui.forge.decor")
    dialogs = LazyModule("untitled3000.ui.forge.dialogs")
    model = LazyModule("untitled3000.ui.forge.model")

log = logging.getLogger(__name__)

START_DELAY = 1.5  # s after the window is created before the first tick
TICK = 1.0  # s between ticks (repository / branch changes, refresh interval)
MODES: tuple[model.ThreadsMode, ...] = ("full", "compact", "off")


@dataclass(eq=False)
class ThreadItem:
    thread: ReviewThread
    loc: ThreadLocation
    handle: int = -1  # anchor marker (decor.ANCHOR_MARKER); -1: no line


@dataclass(eq=False)
class ReviewDoc:
    """Review threads shown in one editor view."""

    view: EditorView
    rel: str
    key: tuple[str, int, int] | None = None  # (repository, state version, number) mapped
    items: list[ThreadItem] = field(default_factory=list)
    gen: int = 0
    mapping: bool = False
    mapping_key: tuple[str, int, int] | None = None  # what the running mapping is for
    margin_keep: int | None = None
    handler: Callable[[stc.StyledTextEvent], None] | None = None
    zoom_handler: Callable[[stc.StyledTextEvent], None] | None = None
    defined: bool = False


class ForgeBridge:
    def __init__(self, frame: MainFrame, pane: ReviewPane) -> None:
        self.frame = frame
        self.app = frame.app
        self.hub: ForgeHub = frame.app.forge
        self.pane = pane
        self.fs: ForgeState | None = None
        self.docs: dict[int, ReviewDoc] = {}  # id(view) → doc
        self.resolved_override: bool | None = None  # forge.toggle_resolved_threads
        self.closed = False
        self._status = ""
        self._timer: Cancellable | None = self.app.dispatcher.call_later(START_DELAY, self._tick)
        self.hub.listeners.append(self._on_state)
        from untitled3000.ui.forge.inbox import InboxView

        self.inbox = InboxView(frame, self)  # review requests waiting for me (counter, pane)

    # -- settings ---------------------------------------------------------------------------
    def threads_mode(self) -> model.ThreadsMode:
        mode = str(self.app.settings.get("forge.threads_in_editor", "full"))
        for m in MODES:
            if m == mode:
                return m
        return "full"

    def show_resolved(self) -> bool:
        if self.resolved_override is not None:
            return self.resolved_override
        return bool(self.app.settings.get("forge.show_resolved_threads", False))

    def wanted(self) -> bool:
        """Load the repository's state without being asked (status bar / pane shown)."""
        return bool(self.app.settings.get("forge.status_bar", True)) or self.pane_shown()

    def pane_shown(self) -> bool:
        return self.frame.panes.is_shown("review")

    # -- lifetime ---------------------------------------------------------------------------
    def close(self) -> None:
        self.closed = True
        if self._on_state in self.hub.listeners:
            self.hub.listeners.remove(self._on_state)
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        self.inbox.close()

    def _tick(self) -> None:
        self._timer = None
        if self.closed or not self.frame:
            return
        self._timer = self.app.dispatcher.call_later(TICK, self._tick)
        self.hub.inbox.start()  # the first poll follows a few seconds later (once per app)
        self.sync_repo()
        fs = self.fs
        if fs is None or fs.loading:
            return
        if fs.status == "idle":
            if self.wanted():
                self.hub.load(fs)
            return
        every = float(self.app.settings.get("forge.refresh_seconds", 120) or 0)
        due = every > 0 and self.frame.IsActive() and time.monotonic() - fs.last_load >= every
        if not fs.ok:
            if fs.status == "error" and due:
                self.hub.load(fs)  # e.g. offline when the project opened: try again
            return
        key = fs.git_branch_key()
        if key is not None and key != fs.branch_key:
            self.hub.load(fs)  # checkout / commit / pull: another change request or head
            return
        if due:
            self.hub.load(fs)

    def sync_repo(self) -> None:
        """Follow the window's repository (project, else the active tab's)."""
        git = self.frame.git
        st = None
        if git.started and self.hub.enabled():
            st = git.project_state or git.current_state()
        fs = self.hub.state_for(st) if st is not None else None
        if fs is not self.fs:
            self.fs = fs
            self._changed()
            if fs is not None and fs.status == "idle" and self.wanted():
                self.hub.load(fs)

    def ensure_loaded(self, *, retry: bool = False) -> ForgeState | None:
        """The window's state, loading it now if nobody asked yet (the pane); ``retry``
        also tries again after a problem (commands: the CLI may be installed by now)."""
        self.sync_repo()
        fs = self.fs
        if fs is None:
            if self.frame.git.started and self.hub.enabled():
                self.frame.set_status_message("No git repository here")
            elif not self.hub.enabled():
                self.frame.set_status_message("Code review is turned off (forge.enabled)")
            return None
        if fs.status == "idle" or (retry and not fs.ok and not fs.loading):
            self.hub.load(fs)
        return fs

    def _on_state(self, fs: ForgeState) -> None:
        if fs is self.fs and not self.closed and self.frame:
            self._changed()

    def _changed(self) -> None:
        self.update_status()
        self.pane.state_changed()
        self.refresh_views()

    def activated(self, active: bool) -> None:
        fs = self.fs
        if active and fs is not None and fs.ok and not fs.loading:
            every = float(self.app.settings.get("forge.refresh_seconds", 120) or 0)
            if every > 0 and time.monotonic() - fs.last_load >= every:
                self.hub.load(fs)

    def settings_changed(self) -> None:
        self.sync_repo()
        self.inbox.update_status()
        for doc in list(self.docs.values()):
            if doc.view:
                self.paint(doc)
        self.refresh_views()
        self.update_status()

    def apply_theme(self) -> None:
        self.pane.apply_theme(self.app.theme)
        for doc in list(self.docs.values()):
            if doc.view:
                decor.define(doc.view, self.app.theme)
                self.paint(doc)

    def reconfigured(self, view: EditorView) -> None:
        doc = self.docs.get(id(view))
        if doc is not None and doc.view is view and doc.defined:
            decor.define(view, self.app.theme)  # StyleClearAll reset the extended styles

    def after_layout_change(self) -> None:
        if self.pane_shown():
            self.pane.ensure_built()
            self.pane.update_caption()
            fs = self.ensure_loaded()
            if fs is not None:
                self.pane.sync()

    def active_changed(self) -> None:
        view = self.frame.active_view()
        if view is not None:
            self.update_view(view)

    # -- status bar -------------------------------------------------------------------------
    def status_text(self) -> str:
        fs = self.fs
        if fs is None or not self.hub.enabled():
            return ""
        if fs.busy:
            return fs.busy
        if not fs.ok or not bool(self.app.settings.get("forge.status_bar", True)):
            return ""
        pending = fs.pending.comments_count if fs.pending is not None else 0
        return model.status_text(fs.current, fs.threads, pending)

    def update_status(self) -> None:
        frame = self.frame
        if self.closed or not frame or frame.IsBeingDeleted():
            return
        text = self.status_text()
        if text != self._status:
            self._status = text
            frame.set_review_status(text)

    # -- editor threads ---------------------------------------------------------------------
    def refresh_views(self) -> None:
        active = self.frame.active_view()
        for view in self.frame.views():
            if view is active or id(view) in self.docs:
                self.update_view(view)
        for key, doc in list(self.docs.items()):
            if not doc.view:
                del self.docs[key]

    def in_change_request(self, view: EditorView) -> bool:
        """``view``'s file is one of the checked-out pull / merge request's changed files
        (comments can be added to it) — no I/O, safe for menus."""
        fs = self.fs
        path = view.buffer.path
        if fs is None or not fs.ok or fs.current is None or path is None:
            return False
        rel = fs.git_state.relpath(path)
        return rel is not None and rel in fs.files

    def _target(self, view: EditorView) -> tuple[ForgeState, ChangeRequest, str] | None:
        fs = self.fs
        path = view.buffer.path
        if fs is None or not fs.ok or fs.current is None or path is None:
            return None
        if self.threads_mode() == "off":
            return None
        rel = fs.git_state.relpath(path)
        if rel is None or rel not in fs.files:
            return None
        return fs, fs.current, rel

    def update_view(self, view: EditorView) -> None:
        """Map and show the threads of ``view``'s file (when the state changed since)."""
        doc = self.docs.get(id(view))
        if doc is not None and doc.view is not view:
            self.docs.pop(id(view), None)
            doc = None
        target = self._target(view)
        if target is None:
            if doc is not None:
                self._drop(doc)
            return
        fs, cr, rel = target
        threads = [t for t in fs.threads if t.path == rel and t.comments]
        if not threads:
            if doc is not None:
                self._drop(doc)
            return
        if doc is None or doc.rel != rel:
            if doc is not None:
                self._drop(doc)
            doc = self._new_doc(view, rel)
        key = (fs.key, fs.version, cr.number)
        if doc.mapping and doc.mapping_key == key:
            return  # already being mapped for this state
        if doc.key == key and not doc.mapping:
            return
        self._map(doc, fs, cr, threads, key)

    def remap(self, view: EditorView) -> None:
        doc = self.docs.get(id(view))
        if doc is not None:
            doc.key = doc.mapping_key = None
        self.update_view(view)

    def _new_doc(self, view: EditorView, rel: str) -> ReviewDoc:
        doc = ReviewDoc(view, rel)

        def on_margin(evt: stc.StyledTextEvent, d: ReviewDoc = doc) -> None:
            self._on_margin(d, evt)

        def on_zoom(evt: stc.StyledTextEvent, d: ReviewDoc = doc) -> None:
            evt.Skip()
            self.app.dispatcher.post(lambda: self._zoomed(d))

        doc.handler = on_margin
        doc.zoom_handler = on_zoom
        view.Bind(stc.EVT_STC_MARGINCLICK, on_margin)
        view.Bind(stc.EVT_STC_ZOOM, on_zoom)
        decor.define(view, self.app.theme)
        doc.defined = True
        self.docs[id(view)] = doc
        return doc

    def _zoomed(self, doc: ReviewDoc) -> None:
        """Bubbles + margin at the new zoom (Scintilla does not scale marker images)."""
        view = doc.view
        if not view or self.docs.get(id(view)) is not doc:
            return
        decor.define_marker(view, self.app.theme)
        if doc.margin_keep is not None:
            doc.margin_keep = decor.show_margin(view, doc.margin_keep)

    def _drop(self, doc: ReviewDoc) -> None:
        self.docs.pop(id(doc.view), None)
        doc.gen += 1
        view = doc.view
        if not view:
            return
        decor.clear(view)
        decor.restore_margin(view, doc.margin_keep)
        view.SetMarginSensitive(MARGIN_SYMBOLS, False)
        if doc.handler is not None:
            view.Unbind(stc.EVT_STC_MARGINCLICK, handler=doc.handler)
        if doc.zoom_handler is not None:
            view.Unbind(stc.EVT_STC_ZOOM, handler=doc.zoom_handler)

    def _map(
        self,
        doc: ReviewDoc,
        fs: ForgeState,
        cr: ChangeRequest,
        threads: list[ReviewThread],
        key: tuple[str, int, int],
    ) -> None:
        view = doc.view
        repo = fs.repo
        assert repo is not None
        doc.gen += 1
        gen = doc.gen
        doc.mapping = True
        doc.mapping_key = key
        text = view.GetText()
        counter = view.change_counter

        async def work() -> list[tuple[ReviewThread, ThreadLocation]]:
            return [(t, await repo.map_thread(cr, t, text=text)) for t in threads]

        def done(pairs: list[tuple[ReviewThread, ThreadLocation]]) -> None:
            if doc.gen != gen or not view or self.docs.get(id(view)) is not doc:
                return
            doc.mapping = False
            if view.change_counter != counter:
                self._map(doc, fs, cr, threads, key)  # typed meanwhile: map the new text
                return
            lines = [loc.line - 1 if loc.line is not None else -1 for _, loc in pairs]
            handles = decor.set_anchors(view, [ln for ln in lines if ln >= 0])
            it = iter(handles)
            doc.items = [
                ThreadItem(t, loc, next(it) if ln >= 0 else -1)
                for (t, loc), ln in zip(pairs, lines, strict=True)
            ]
            doc.key = key
            self.paint(doc)

        def failed(exc: BaseException) -> None:
            if doc.gen == gen:
                doc.mapping = False
            log.warning("mapping review threads failed: %s", exc)

        run_async(self.app.runtime, self.app.dispatcher, work(), on_done=done, on_error=failed)

    def paint(self, doc: ReviewDoc) -> None:
        view = doc.view
        if not view:
            return
        mode = self.threads_mode()
        groups: dict[int, list[list[tuple[str, int]]]] = {}
        for item in self.visible(doc):
            line = decor.anchor_line(view, item.handle)
            block = model.thread_lines(item.thread, item.loc, mode=mode) if mode != "off" else []
            groups.setdefault(line, []).append(block)
        rows = [(line, *model.annotation(blocks)) for line, blocks in sorted(groups.items())]
        decor.paint(view, rows)
        if rows:
            doc.margin_keep = decor.show_margin(view, doc.margin_keep)
            view.SetMarginSensitive(MARGIN_SYMBOLS, True)
        else:
            decor.restore_margin(view, doc.margin_keep)
            doc.margin_keep = None
            view.SetMarginSensitive(MARGIN_SYMBOLS, False)

    def visible(self, doc: ReviewDoc) -> list[ThreadItem]:
        """Items shown in the editor (resolved ones only when asked), with a line."""
        show_resolved = self.show_resolved()
        out: list[ThreadItem] = []
        for item in doc.items:
            if item.handle < 0 or (item.thread.resolved and not show_resolved):
                continue
            if decor.anchor_line(doc.view, item.handle) >= 0:
                out.append(item)
        return out

    def threads_at(self, view: EditorView, line: int) -> list[ThreadItem]:
        doc = self.docs.get(id(view))
        if doc is None or doc.view is not view:
            return []
        return [i for i in self.visible(doc) if decor.anchor_line(view, i.handle) == line]

    def toggle_resolved(self) -> None:
        self.resolved_override = not self.show_resolved()
        for doc in list(self.docs.values()):
            self.paint(doc)
        shown = "shown" if self.resolved_override else "hidden"
        self.frame.set_status_message(f"Resolved review threads {shown}")

    def _on_margin(self, doc: ReviewDoc, evt: stc.StyledTextEvent) -> None:
        if evt.GetMargin() != MARGIN_SYMBOLS:
            evt.Skip()
            return
        view = doc.view
        line = view.LineFromPosition(evt.GetPosition())
        items = self.threads_at(view, line)
        if not items:  # what the margin does when it is not sensitive: select the line
            start = view.PositionFromLine(line)
            nxt = line + 1
            end = view.PositionFromLine(nxt) if nxt < view.GetLineCount() else view.GetLength()
            view.SetSelection(start, end)
            return
        self.thread_menu(view, items)

    # -- thread menu ------------------------------------------------------------------------
    def thread_actions(self, item: ThreadItem) -> list[tuple[str, Callable[[], None]]]:
        t = item.thread
        fs = self.fs
        cr = fs.current if fs is not None else None
        if fs is None or cr is None:
            return []
        acts: list[tuple[str, Callable[[], None]]] = []
        if t.viewer_can_reply:
            acts.append(("Reply…", lambda: self.reply(fs, cr, t)))
        if t.resolvable and t.viewer_can_resolve:
            label = "Unresolve" if t.resolved else "Resolve"
            acts.append((label, lambda: self.set_resolved(fs, cr, t, not t.resolved)))
        view = self.frame.active_view()
        for c in t.comments:
            if c.suggestions and view is not None:
                acts.append(
                    (
                        f"Apply Suggestion from {c.author}",
                        lambda c=c: self.apply_suggestion(view, item, c),
                    )
                )
        for c in t.comments:
            if c.viewer_can_edit:
                acts.append(
                    (f"Edit My Comment ({_short(c.body)})…", lambda c=c: self.edit(fs, cr, c))
                )
            if c.viewer_can_delete:
                acts.append(
                    (f"Delete My Comment ({_short(c.body)})…", lambda c=c: self.delete(fs, cr, c))
                )
        url = t.first.url if t.first is not None else ""
        if url:
            acts.append(("Open in Browser", lambda: dialogs.open_url(url)))
        return acts

    def thread_menu(self, view: EditorView, items: list[ThreadItem]) -> None:
        menu = wx.Menu()

        def fill(m: wx.Menu, item: ThreadItem) -> None:
            for label, fn in self.thread_actions(item):
                mi = m.Append(wx.ID_ANY, label)
                m.Bind(wx.EVT_MENU, lambda e, f=fn: wx.CallAfter(f), mi)

        if len(items) == 1:
            fill(menu, items[0])
        else:
            for item in items:
                sub = wx.Menu()
                fill(sub, item)
                menu.AppendSubMenu(sub, model.thread_label(item.thread, width=40))
        view.PopupMenu(menu)
        menu.Destroy()

    # -- helpers ----------------------------------------------------------------------------
    def need_repo(self) -> ForgeState | None:
        fs = self.ensure_loaded(retry=True)
        if fs is None:
            return None
        if not fs.ok:
            if fs.loading or fs.status == "opening":
                self.frame.set_status_message("Code review: still loading…")
            elif fs.problem is not None:
                hint = f" — {fs.problem.hint}" if fs.problem.hint else ""
                self.frame.show_error(f"{fs.problem.message}{hint}")
            return None
        return fs

    def need_current(self, *, open_only: bool = True) -> tuple[ForgeState, ChangeRequest] | None:
        """The current branch's change request (the one checked out), else a message."""
        fs = self.need_repo()
        if fs is None:
            return None
        cr = fs.current
        if cr is None:
            if fs.loading:
                self.frame.set_status_message("Code review: still loading…")
            else:
                self.frame.set_status_message(
                    f"The current branch has no {fs.noun} (check one out, or create one)"
                )
            return None
        if open_only and not cr.is_open:
            self.frame.set_status_message(f"{cr.ref} is {cr.state}")
            return None
        return fs, cr

    def target(self) -> tuple[ForgeState, ChangeRequest] | None:
        """The pane's selected change request (pane shown), else the current branch's."""
        fs = self.need_repo()
        if fs is None:
            return None
        sel = self.pane.selected if self.pane_shown() else None
        if sel is not None:
            return fs, sel
        return self.need_current(open_only=False)

    def run(
        self,
        fs: ForgeState,
        coro: Any,
        *,
        label: str = "",
        done: str | Callable[[Any], None] | None = None,
        on_error: Callable[[BaseException], None] | None = None,
        reload: bool = True,
    ) -> None:
        def ok(result: Any) -> None:
            if callable(done):
                done(result)
            elif done:
                self.frame.set_status_message(done)
            self.pane.after_operation()

        self.hub.run(fs, coro, label=label, on_done=ok, on_error=on_error, reload=reload)

    def item_at_caret(self, view: EditorView | None) -> ThreadItem | None:
        if view is None:
            return None
        items = self.threads_at(view, view.GetCurrentLine())
        if not items:
            self.frame.set_status_message(
                "No review thread on this line (Code Review: Next Thread finds one)"
            )
            return None
        return items[0]

    # -- threads: reply / resolve / edit / delete -------------------------------------------
    def reply(self, fs: ForgeState, cr: ChangeRequest, thread: ReviewThread) -> None:
        repo = fs.repo
        if repo is None:
            return
        if not thread.viewer_can_reply:
            self.frame.set_status_message("You cannot reply to this thread")
            return
        pending = fs.pending if fs.current is not None and fs.current.number == cr.number else None
        first = thread.first
        context = f"{first.author}: {_short(first.body, 80)}" if first is not None else ""
        answer = dialogs.ask_comment(
            self.frame,
            f"Reply — {model.thread_label(thread, width=40)}",
            context=context,
            pending=pending.comments_count if pending is not None else None,
            allow_review=cr.is_open,
        )
        if answer is None:
            return

        async def op() -> Comment:
            review = None
            if answer.mode == "review":
                review = pending or await repo.start_review(cr)
            return await repo.reply(cr, thread, answer.body, review=review)

        msg = "Reply added to your review" if answer.mode == "review" else "Reply posted"
        self.run(fs, op(), label="Replying…", done=msg)

    def set_resolved(
        self, fs: ForgeState, cr: ChangeRequest, thread: ReviewThread, resolved: bool
    ) -> None:
        repo = fs.repo
        if repo is None:
            return
        word = "Resolved" if resolved else "Unresolved"
        self.run(
            fs,
            repo.set_resolved(cr, thread, resolved),
            label=f"{word[:-1]}ing…",
            done=f"{word} the thread",
        )

    def edit(self, fs: ForgeState, cr: ChangeRequest, comment: Comment) -> None:
        repo = fs.repo
        if repo is None:
            return
        body = dialogs.ask_text(self.frame, "Edit Comment", initial=comment.body)
        if body is None or body == comment.body:
            return
        self.run(fs, repo.edit_comment(cr, comment, body), label="Saving…", done="Comment edited")

    def delete(self, fs: ForgeState, cr: ChangeRequest, comment: Comment) -> None:
        repo = fs.repo
        if repo is None:
            return
        if not dialogs.confirm(
            self.frame, f"Delete your comment?\n\n{_short(comment.body, 200)}", action="Delete"
        ):
            return
        self.run(fs, repo.delete_comment(cr, comment), label="Deleting…", done="Comment deleted")

    def own_comments(self, thread: ReviewThread) -> list[Comment]:
        return [c for c in thread.comments if c.viewer_can_edit]

    def general_comment(self, fs: ForgeState, cr: ChangeRequest) -> None:
        repo = fs.repo
        if repo is None:
            return
        body = dialogs.ask_text(self.frame, f"Comment on {cr.ref}", f"{cr.ref} {cr.title}")
        if body is None:
            return
        self.run(fs, repo.add_general_comment(cr, body), label="Commenting…", done="Comment posted")

    # -- suggestions ------------------------------------------------------------------------
    def apply_suggestion(
        self, view: EditorView, item: ThreadItem, comment: Comment | None = None
    ) -> None:
        fs = self.fs
        cr = fs.current if fs is not None else None
        repo = fs.repo if fs is not None else None
        if fs is None or cr is None or repo is None:
            return
        comments = [c for c in item.thread.comments if c.suggestions]
        if comment is None:
            if not comments:
                self.frame.set_status_message("This thread has no suggested change")
                return
            comment = comments[-1]
        text = view.GetText()
        counter = view.change_counter
        thread = item.thread
        c = comment

        def ready(edit: LineEdit) -> None:
            if not view:
                return
            if view.change_counter != counter:
                self.frame.set_status_message("The file changed meanwhile — try again")
                return
            if not edit.exact and not dialogs.confirm(
                self.frame,
                "The commented code changed since the suggestion was made (or the comment "
                f"is outdated).\n\nReplace lines {edit.start}-{edit.end} anyway?",
                action="Apply",
            ):
                return
            self.apply_edit(view, edit)
            self.frame.set_status_message(
                f"Applied {c.author}'s suggestion (lines {edit.start}-{edit.end}) — "
                "review and commit it"
            )
            self.remap(view)

        self.hub.run(
            fs, repo.suggestion_edit(cr, thread, c, text=text), on_done=ready, reload=False
        )

    def apply_edit(self, view: EditorView, edit: LineEdit) -> None:
        """Replace lines ``edit.start..edit.end`` (1-based) as one undo step, with the
        buffer's line endings."""
        eol = {stc.STC_EOL_CRLF: "\r\n", stc.STC_EOL_CR: "\r"}.get(view.GetEOLMode(), "\n")
        count = view.GetLineCount()
        start = view.PositionFromLine(max(0, edit.start - 1))
        if edit.end < count:
            end = view.PositionFromLine(edit.end)
            repl = "".join(ln + eol for ln in edit.lines)
        else:  # the last line has no line end
            end = view.GetLength()
            repl = eol.join(edit.lines)
        with view.undo_group():
            view.SetTargetRange(start, end)
            view.ReplaceTarget(repl)
        view.GotoPos(start)

    # -- new comments -----------------------------------------------------------------------
    def add_comment(self, view: EditorView | None) -> None:
        if view is None:
            return
        found = self.need_current()
        if found is None:
            return
        fs, cr = found
        repo = fs.repo
        path = view.buffer.path
        rel = fs.git_state.relpath(path) if path is not None else None
        if repo is None or rel is None:
            self.frame.set_status_message("This file is not in the repository")
            return
        a = view.GetSelectionNAnchor(view.GetMainSelection())
        c = view.GetSelectionNCaret(view.GetMainSelection())

        def lc(pos: int) -> tuple[int, int]:
            line = view.LineFromPosition(pos)
            return line, pos - view.PositionFromLine(line)

        line, start = model.comment_lines(lc(a), lc(c))
        text = view.GetText()

        async def find() -> tuple[DiffPosition, PendingReview | None]:
            pos = await repo.position_for(cr, rel, line, start_line=start, text=text)
            return pos, await repo.pending_review(cr)

        def found_pos(result: tuple[DiffPosition, PendingReview | None]) -> None:
            pos, pending = result
            self._ask_new_comment(fs, cr, rel, line, start, pos, pending)

        def failed(exc: BaseException) -> None:
            from untitled3000.services.forge import NotInDiff

            if isinstance(exc, NotInDiff):
                self.frame.show_error(
                    f"Cannot comment on {model.lines_label(line, start)}: {exc.reason}"
                )
                return
            self.hub.report(fs, exc)

        self.hub.run(fs, find(), on_done=found_pos, on_error=failed, reload=False)

    def _ask_new_comment(
        self,
        fs: ForgeState,
        cr: ChangeRequest,
        rel: str,
        line: int,
        start: int | None,
        pos: DiffPosition,
        pending: PendingReview | None,
    ) -> None:
        repo = fs.repo
        if repo is None:
            return
        where = f"{rel} — {model.lines_label(line, start)}"
        if not pos.in_diff:
            where += " (outside the diff)"
        answer = dialogs.ask_comment(
            self.frame,
            f"Comment on {cr.ref}",
            context=where,
            pending=pending.comments_count if pending is not None else None,
        )
        if answer is None:
            return

        async def op() -> Comment:
            review = None
            if answer.mode == "review":
                review = pending or await repo.start_review(cr)
            return await repo.add_comment(cr, pos, answer.body, review=review)

        msg = "Comment added to your review" if answer.mode == "review" else "Comment posted"
        self.run(fs, op(), label="Commenting…", done=msg)

    # -- reviews ----------------------------------------------------------------------------
    def start_review(self) -> None:
        found = self.need_current()
        if found is None:
            return
        fs, cr = found
        repo = fs.repo
        assert repo is not None
        if fs.pending is not None:
            n = fs.pending.comments_count
            self.frame.set_status_message(f"A review is already pending ({n} comments)")
            return
        self.run(
            fs,
            repo.start_review(cr),
            label="Starting a review…",
            done="Review started: new comments and replies are added to it until you submit",
        )

    def submit_review(self) -> None:
        found = self.need_current()
        if found is None:
            return
        fs, cr = found
        repo = fs.repo
        assert repo is not None
        pending = fs.pending
        note = ""
        if not repo.can_request_changes:
            note = "GitLab: Request changes is not available through its API."
        answer = dialogs.ask_submit(
            self.frame,
            noun=f"{cr.ref} {cr.title}",
            pending=pending.comments_count if pending is not None else 0,
            can_request_changes=repo.can_request_changes,
            note=note,
        )
        if answer is None:
            return

        def done(warnings: tuple[str, ...]) -> None:
            word = {"approve": "Approved", "request_changes": "Requested changes on"}.get(
                answer.verdict, "Reviewed"
            )
            msg = f"{word} {cr.ref}"
            if warnings:
                self.frame.show_error(f"{msg} — {'; '.join(warnings)}")
            else:
                self.frame.set_status_message(msg)

        self.run(
            fs,
            repo.submit_review(cr, pending, answer.verdict, answer.body),
            label="Submitting the review…",
            done=done,
        )

    def discard_review(self) -> None:
        found = self.need_current()
        if found is None:
            return
        fs, cr = found
        repo = fs.repo
        assert repo is not None
        pending = fs.pending
        if pending is None:
            self.frame.set_status_message("No pending review")
            return
        n = pending.comments_count
        if not dialogs.confirm(
            self.frame,
            f"Discard your pending review on {cr.ref} and its {n} comment(s)?",
            action="Discard",
        ):
            return
        self.run(fs, repo.discard_review(cr, pending), label="Discarding…", done="Review discarded")

    def unapprove(self) -> None:
        found = self.target()
        if found is None:
            return
        fs, cr = found
        repo = fs.repo
        assert repo is not None
        if not repo.can_unapprove:
            self.frame.set_status_message(
                "GitHub has no un-approve (dismissing needs admin rights)"
            )
            return
        self.run(fs, repo.unapprove(cr), label="Revoking…", done=f"Approval of {cr.ref} revoked")

    # -- navigation -------------------------------------------------------------------------
    def next_thread(self, view: EditorView | None, forward: bool = True) -> None:
        fs = self.fs
        if fs is None or not fs.ok or fs.current is None:
            self.frame.set_status_message("No pull / merge request for the current branch")
            return
        show_resolved = self.show_resolved()
        here_rel: str | None = None
        here_line = -1
        if view is not None and view.buffer.path is not None:
            here_rel = fs.git_state.relpath(view.buffer.path)
            here_line = view.GetCurrentLine()
        doc = self.docs.get(id(view)) if view is not None else None
        stops: list[tuple[str, int]] = []  # (rel, 0-based line)
        if doc is not None and doc.view is view:
            for item in self.visible(doc):
                stops.append((doc.rel, decor.anchor_line(doc.view, item.handle)))
        for t in fs.threads:
            if t.path is None or t.path == (doc.rel if doc is not None else None):
                continue
            if t.resolved and not show_resolved:
                continue
            ln = t.line if t.line is not None else t.original_line
            stops.append((t.path, (ln or 1) - 1))
        if not stops:
            self.frame.set_status_message("No review threads")
            return
        stops = sorted(set(stops))
        here = (here_rel or "", here_line)
        if forward:
            target = next((s for s in stops if s > here), stops[0])
        else:
            target = next((s for s in reversed(stops) if s < here), stops[-1])
        n = stops.index(target) + 1
        rel, line = target
        self.frame.set_status_message(f"Review thread {n} of {len(stops)}")
        if view is not None and rel == here_rel:
            _goto(view, line)
            return
        path = fs.git_state.repo.abspath(rel)
        self.frame.open_file(path, then=lambda v: _goto(v, line))

    def open_changed_file(self, fs: ForgeState, cr: ChangeRequest, f: ChangedFile) -> None:
        """Open a changed file of the checked-out change request at its first review thread
        (else at its first changed line); threads show inline as annotations."""
        path = fs.git_state.repo.abspath(f.path)
        first = sorted(
            (t.line or t.original_line or 1)
            for t in (fs.threads if fs.current is not None else [])
            if t.path == f.path and not t.resolved
        )
        line = first[0] if first else _first_changed_line(f)

        def arrived(v: EditorView) -> None:
            _goto(v, line - 1)

        self.frame.open_file(path, then=arrived)

    def show_patch(self, cr: ChangeRequest, f: ChangedFile) -> None:
        """The file's diff in the change request (as the forge shows it) in a read-only tab."""
        name = f.path.rsplit("/", 1)[-1]
        self.frame.git.open_text_tab(f"{name} ({cr.ref})", model.patch_text(f), syntax="diff")

    def open_thread(self, fs: ForgeState, cr: ChangeRequest, thread: ReviewThread) -> None:
        """Open a thread's file at its line; outdated ones at the line they were made on,
        with a note."""
        repo = fs.repo
        if repo is None or thread.path is None:
            return
        path = fs.git_state.repo.abspath(thread.path)
        if not path.exists():
            self.frame.show_error(f"{thread.path} does not exist in the working tree")
            return
        is_current = fs.current is not None and fs.current.number == cr.number
        view = self.frame.find_view(path)
        if is_current and view is not None:
            doc = self.docs.get(id(view))
            item = next((i for i in (doc.items if doc else []) if i.thread.id == thread.id), None)
            if item is not None and item.handle >= 0:
                self.frame.focus_view(view)
                _goto(view, decor.anchor_line(view, item.handle))
                self._note(thread, item.loc)
                return
        text = view.GetText() if view is not None else None

        def located(loc: ThreadLocation) -> None:
            line = loc.line or thread.original_line or thread.line or 1

            def arrived(v: EditorView) -> None:
                _goto(v, line - 1)
                # after open_file's own status message
                self.app.dispatcher.post(lambda: self._note(thread, loc))

            self.frame.open_file(path, then=arrived)

        self.hub.run(fs, repo.map_thread(cr, thread, text=text), on_done=located, reload=False)

    def _note(self, thread: ReviewThread, loc: ThreadLocation) -> None:
        if loc.line is None:
            line = thread.original_line or thread.line
            self.frame.set_status_message(
                f"Shown at line {line} of the version it was made on: {loc.reason}", timeout=10
            )
        elif thread.outdated:
            self.frame.set_status_message(
                f"Outdated comment: made on line {thread.original_line} of an older version "
                f"— shown at line {loc.line} now",
                timeout=10,
            )
        elif not loc.exact:
            self.frame.set_status_message(
                "The commented line changed since — shown at the nearest line", timeout=8
            )

    # -- change requests --------------------------------------------------------------------
    def open_in_browser(self, cr: ChangeRequest | None = None) -> None:
        if cr is None:
            found = self.target()
            if found is None:
                return
            cr = found[1]
        if cr.url:
            dialogs.open_url(cr.url)
            self.frame.set_status_message(f"Opened {cr.ref} in the browser")

    def refresh(self) -> None:
        fs = self.ensure_loaded()
        if fs is None:
            return
        if not fs.loading:
            self.hub.load(fs)
        self.pane.reload()
        self.frame.set_status_message("Code review: refreshing…")

    def set_draft(self, cr: ChangeRequest | None, draft: bool) -> None:
        if cr is None:
            found = self.target()
            if found is None:
                return
            fs, cr = found
        else:
            fs = self.need_repo()
            if fs is None:
                return
        repo = fs.repo
        assert repo is not None
        if not cr.is_open:
            self.frame.set_status_message(f"{cr.ref} is {cr.state}")
            return
        if cr.draft == draft:
            self.frame.set_status_message(f"{cr.ref} is {'a draft' if draft else 'ready'} already")
            return
        what = "draft" if draft else "ready for review"
        self.run(fs, repo.set_draft(cr, draft), label="Updating…", done=f"{cr.ref} is {what}")

    def checkout(self, cr: ChangeRequest | None = None) -> None:
        fs = self.need_repo()
        if fs is None:
            return
        repo = fs.repo
        assert repo is not None
        if cr is None:
            sel = self.pane.selected if self.pane_shown() else None
            if sel is not None:
                cr = sel
            else:
                self._pick_and_checkout(fs, repo)
                return
        status = fs.git_state.status
        dirty = [
            e.path
            for e in (status.entries if status else ())
            if e.kind not in ("untracked", "ignored")
        ]
        if dirty:
            names = ", ".join(p.rsplit("/", 1)[-1] for p in dirty[:5])
            more = f" and {len(dirty) - 5} more" if len(dirty) > 5 else ""
            if not dialogs.confirm(
                self.frame,
                f"The working tree has uncommitted changes ({names}{more}).\n\n"
                f"Check out {cr.ref} anyway? git keeps the changes if they do not conflict, "
                "otherwise it refuses.",
                action="Check Out",
            ):
                return
        git_state = fs.git_state

        def done(branch: str) -> None:
            self.frame.set_status_message(f"Checked out {cr.ref} as {branch}")
            self.app.git.refresh(git_state, delay=0)
            self.app.watcher.poll_all_now()

        self.run(fs, repo.checkout(cr), label=f"Checking out {cr.ref}…", done=done)

    def _pick_and_checkout(self, fs: ForgeState, repo: ForgeRepo) -> None:
        from untitled3000.ui.palette import QuickItem

        def show(page: Any) -> None:
            items = [
                QuickItem(f"{c.ref} {c.title}", f"{c.author} · {c.source_branch}", c)
                for c in page.items
            ]
            if not items:
                self.frame.set_status_message(f"No open {fs.noun}s")
                return
            self.frame.quick_panel().show(
                items, lambda it: self.checkout(it.payload), placeholder=f"Check out a {fs.noun}…"
            )

        self.hub.run(fs, repo.list_change_requests("open"), on_done=show, reload=False)

    def merge(self, cr: ChangeRequest | None = None) -> None:
        if cr is None:
            found = self.target()
            if found is None:
                return
            fs, cr = found
        else:
            fs = self.need_repo()
            if fs is None:
                return
        repo = fs.repo
        assert repo is not None
        if not cr.is_open:
            self.frame.set_status_message(f"{cr.ref} is {cr.state}")
            return
        c = cr

        def ask(full: ChangeRequest) -> None:
            warn = []
            if full.draft:
                warn.append(
                    f"It is a draft — mark it ready first ({fs.noun}s in draft cannot be merged)."
                )
            if full.mergeable == "conflicting":
                warn.append("It has merge conflicts with the target branch.")
            if full.checks.state in ("failure", "pending"):
                warn.append(f"Checks: {full.checks.state}.")
            if full.review_decision in ("changes_requested", "review_required"):
                warn.append(f"Review: {full.review_decision.replace('_', ' ')}.")
            methods = (
                ["merge", "squash", "rebase"] if repo.kind == "github" else ["merge", "squash"]
            )
            answer = dialogs.ask_merge(
                self.frame,
                f"{full.ref} {full.title} ({full.source_branch} → {full.target_branch})",
                methods,
                warning="\n".join(warn),
            )
            if answer is None:
                return
            self.run(
                fs,
                repo.merge(full, answer.method, delete_branch=answer.delete_branch),  # type: ignore[arg-type]
                label=f"Merging {full.ref}…",
                done=f"Merged {full.ref}",
            )

        self.hub.run(fs, repo.get(c.number), on_done=ask, reload=False)

    def create(self) -> None:
        fs = self.need_repo()
        if fs is None:
            return
        repo = fs.repo
        assert repo is not None
        status = fs.git_state.status
        branch = status.branch.head if status is not None else None
        if branch is None:
            self.frame.show_error(f"Create {fs.noun}: HEAD is detached — check out a branch first")
            return
        git_repo = fs.git_state.repo
        b = branch

        async def prepare() -> tuple[str, str | None, list[str]]:
            base = await repo.default_branch()
            message = await git_repo.head_message()
            branches = await git_repo.branches()
            remote = repo.ref.remote or "origin"
            names = [
                x.name.split("/", 1)[1]
                for x in branches
                if x.is_remote and x.name.startswith(remote + "/") and not x.symref
            ]
            return base, message, names

        def ask(result: tuple[str, str | None, list[str]]) -> None:
            base, message, names = result
            subject, body = model.split_message(message)
            defaults = dialogs.CreateDefaults(
                noun=fs.noun,
                branch=b,
                base=base,
                bases=tuple(n for n in names if n != b),
                title=model.default_title(b, subject),
                body=body,
            )
            answer = dialogs.ask_create(self.frame, defaults)
            if answer is not None:
                self._do_create(fs, answer, push=False)

        self.hub.run(fs, prepare(), on_done=ask, reload=False)

    def _do_create(self, fs: ForgeState, inp: dialogs.CreateInput, *, push: bool) -> None:
        from untitled3000.services.forge import BranchNotPushed

        repo = fs.repo
        assert repo is not None

        def created(res: CreateResult) -> None:
            cr = res.change_request
            msg = f"Created {cr.ref}{' (draft)' if cr.draft else ''}"
            if res.pushed:
                msg += " — the branch was pushed first"
            if res.warnings:
                self.frame.show_error(f"{msg}; {'; '.join(res.warnings)}")
            else:
                self.frame.set_status_message(msg)
            self.app.git.refresh(fs.git_state, delay=0)
            self.show_pane(select=cr)
            if cr.url and dialogs.confirm(
                self.frame, f"{msg}.\n\nOpen {cr.ref} in the browser?", action="Open"
            ):
                dialogs.open_url(cr.url)

        def failed(exc: BaseException) -> None:
            if isinstance(exc, BranchNotPushed):
                if exc.reason == "ahead":
                    why = f"The branch {exc.branch} has {exc.ahead} commit(s) that are not pushed."
                else:
                    why = f"The branch {exc.branch} is not on the remote yet."
                if dialogs.confirm(
                    self.frame,
                    f"{why}\n\nPush it and create the {fs.noun}?",
                    action="Push and Create",
                ):
                    self._do_create(fs, inp, push=True)
                return
            self.hub.report(fs, exc)

        self.run(
            fs,
            repo.create(
                inp.title,
                inp.body,
                base=inp.base or None,
                draft=inp.draft,
                reviewers=model.parse_names(inp.reviewers),
                labels=model.parse_labels(inp.labels),
                push=push,
            ),
            label="Pushing and creating…" if push else f"Creating the {fs.noun}…",
            done=created,
            on_error=failed,
        )

    # -- pane -------------------------------------------------------------------------------
    def show_pane(self, *, select: ChangeRequest | None = None, current: bool = False) -> None:
        frame = self.frame
        frame.panes.show("review", True)
        frame.after_layout_change()
        if select is not None:
            self.pane.select_number(select.number, reload=True)
        elif current and self.fs is not None and self.fs.current is not None:
            self.pane.select_number(self.fs.current.number)

    def toggle_pane(self) -> None:
        self.frame.panes.toggle("review")
        self.frame.after_layout_change()

    def show_in_pane(self, number: int) -> None:
        """Show the pane with ``number`` of the window's repository selected."""
        self.frame.panes.show("review", True)
        self.frame.after_layout_change()
        self.pane.select_number(number, reload=True)

    def show_waiting(self) -> None:
        """Show the pane filtered to the ones waiting for my review."""
        self.frame.panes.show("review", True)
        self.frame.after_layout_change()
        self.pane.set_filter("waiting")

    def report(self, exc: BaseException) -> None:
        self.hub.report(self.fs, exc)


def _first_changed_line(f: ChangedFile) -> int:
    """1-based new-side line of the first hunk (1 without a patch)."""
    import re

    m = re.search(r"^@@ -\d+(?:,\d+)? \+(\d+)", f.patch or "", re.M)
    return max(1, int(m.group(1))) if m else 1


def _goto(view: EditorView, line: int) -> None:
    line = max(0, min(line, view.GetLineCount() - 1))
    view.GotoLine(line)
    view.EnsureVisibleEnforcePolicy(line)
    view.VerticalCentreCaret()


def _short(text: str, width: int = 30) -> str:
    s = " ".join(text.split())
    return s if len(s) <= width else s[: width - 1] + "…"
