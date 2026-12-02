"""Editor features on top of the LSP bridge: completion, signature help, hover, navigation,
rename, formatting, code actions, problem navigation, workspace symbols, applying edits.

Everything runs on the GUI thread; requests are ``concurrent.futures.Future``\\ s from the
manager, answered through ``dispatcher.post``. Results that arrive after the user moved on
(another tab, newer request) are dropped.

**Completion** asks the language server and the plugins' completion providers (API 1.3.0,
``ui/plugins/providers.py``) side by side — a :class:`_Request` collects their answers and
the popup shows what has arrived, merged into one list (``core/plugin_completion.py``),
taking later answers as they come. Typing on filters it client-side; the request and the
list end when the caret leaves the word (another line, before its start, a character
that is neither a word character nor a trigger), another tab or Esc — a plugin's
coroutine still running is cancelled then.
"""

from __future__ import annotations

import concurrent.futures
import functools
import logging
import os
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

import wx
import wx.stc as stc

from untitled3000.core.async_bridge import Cancellable
from untitled3000.core.completion import (
    CompletionFilter,
    CompletionItem,
    CompletionList,
    completion_edit,
    completion_item_from_lsp,
    completion_list_from_lsp,
    is_word_char,
    word_prefix,
)
from untitled3000.core.fuzzy import Match, match_prepared, prepare
from untitled3000.core.markup import signature_help_text, to_plain_text
from untitled3000.core.paths import path_key
from untitled3000.core.plugin_completion import (
    merge_completions,
    plugin_completion,
    plugin_completion_edit,
    replace_columns,
)
from untitled3000.core.providers import (
    HoverPart,
    Stamp,
    Target,
    is_stale,
    merge_hovers,
    merge_targets,
)
from untitled3000.core.symbols import from_workspace_symbols
from untitled3000.core.text_edits import (
    TextEdit,
    plan_workspace_edit,
    text_edits_from_lsp,
    to_replacements,
)
from untitled3000.core.textpos import Pos, Span, span_from_lsp
from untitled3000.core.workspace_edit import (
    STALE,
    DiskEdit,
    EditRefused,
    FileTarget,
    Origin,
    file_targets,
    needs_confirmation,
    prepare_disk_edits,
    refusal,
    restore_disk_edits,
    write_disk_edits,
)
from untitled3000.services.lsp.uris import uri_to_path
from untitled3000.ui.completion_popup import CompletionPopup, PopupRow
from untitled3000.ui.editor import tips
from untitled3000.ui.palette import QuickItem

if TYPE_CHECKING:
    from untitled3000.ui.editor.view import EditorView
    from untitled3000.ui.lsp.bridge import LspBridge, ViewDoc
    from untitled3000.ui.lsp.hub import ProjectLsp
    from untitled3000.ui.main_frame import MainFrame
    from untitled3000.ui.plugins.providers import ProviderRun

log = logging.getLogger(__name__)

MAX_ROWS = 50
DOC_DELAY = 0.08
WS_SYMBOL_DELAY = 0.15
_SEVERITY_GLYPH = {1: "✕", 2: "⚠", 3: "i", 4: "·"}

Replacement = tuple[int, int, str]


def _pos(p: Pos) -> dict[str, int]:
    return {"line": p.line, "character": p.col}


def _range(a: Pos, b: Pos) -> dict[str, dict[str, int]]:
    return {"start": _pos(a), "end": _pos(b)}


def line_text(view: EditorView, line: int) -> str:
    return view.GetLine(line).rstrip("\r\n")


def trim_replacement(view: EditorView, start: int, end: int, text: str) -> Replacement:
    """Shrink a replacement to the part that really changes (formatters often replace the
    whole document) so carets, folds and markers outside it stay put."""
    old = view.GetTextRangeRaw(start, end)
    new = text.encode("utf-8")
    p = 0
    limit = min(len(old), len(new))
    while p < limit and old[p] == new[p]:
        p += 1
    s = 0
    while s < limit - p and old[len(old) - 1 - s] == new[len(new) - 1 - s]:
        s += 1
    # never split a UTF-8 character (a continuation byte at the cut means we are inside one)
    while p > 0 and p < len(new) and new[p] & 0xC0 == 0x80:
        p -= 1
    while s > 0 and new[len(new) - s] & 0xC0 == 0x80:
        s -= 1
    return start + p, end - s, new[p : len(new) - s].decode("utf-8", errors="replace")


def apply_replacements(view: EditorView, reps: Sequence[Replacement]) -> None:
    """Apply ``(start, end, text)`` byte replacements (sorted descending) as one undo step."""
    if not reps:
        return
    with view.undo_group():
        for start, end, text in reps:
            if len(reps) == 1:
                start, end, text = trim_replacement(view, start, end, text)
            view.SetTargetRange(start, end)
            view.ReplaceTarget(text)


@dataclass(eq=False)
class _Request:
    """One ask for completions on ``line`` (from ``start_col``: the word's start or the
    trigger): the language server's and the plugins' answers so far."""

    view: EditorView
    line: int
    start_col: int  # the caret must stay at or after this byte column
    trigger: str | None
    explicit: bool  # the command: say so when nothing came
    lsp: CompletionList = field(default_factory=CompletionList)
    lsp_waiting: bool = False
    lsp_exc: BaseException | None = None
    # (view change counter, caret column) of the last ask: an incomplete list is asked
    # for again only when typing changed them (else every answer re-asked, forever)
    lsp_asked: tuple[int, int] | None = None
    lsp_line_len: int | None = None  # the caret line's UTF-8 length when ``lsp`` was asked
    # provider seq → (plugin name, its items)
    plugins: dict[int, tuple[str, tuple[CompletionItem, ...]]] = field(default_factory=dict)
    run: ProviderRun | None = None  # the plugins' providers, while they work

    @property
    def waiting(self) -> bool:
        return self.lsp_waiting or self.run is not None

    def merged(self) -> CompletionList:
        """The server's items, then each provider's (plugin name, registration order)."""
        order = sorted(self.plugins.items(), key=lambda kv: (kv[1][0], kv[0]))
        return merge_completions(self.lsp, [items for _seq, (_name, items) in order])


@dataclass
class _Completion:
    """The list shown (hidden while nothing matches and answers are on their way)."""

    view: EditorView
    clist: CompletionList
    filter: CompletionFilter
    line: int
    start_col: int  # caret must stay at or after this byte column
    request: _Request
    counter: int = -1  # the view's change counter when last filtered


class LspFeatures:
    def __init__(self, frame: MainFrame, bridge: LspBridge) -> None:
        self.frame = frame
        self.bridge = bridge
        self._popup: CompletionPopup | None = None
        self._comp: _Completion | None = None
        self._request: _Request | None = None
        self._comp_future: concurrent.futures.Future[Any] | None = None
        self._generation = 0
        self._doc_timer: Cancellable | None = None
        self._doc_future: concurrent.futures.Future[Any] | None = None
        self._sig: tuple[EditorView, int, int] | None = None  # (view, line, start offset)
        self._sig_seq = 0  # bumped per signature help request: only the newest answer shows
        self._hover_view: EditorView | None = None
        self._hover_text = ""
        self._dwell = 0  # bumped on every dwell start/end: a late hover answer must not stick
        self._hover_run: ProviderRun | None = None  # the plugins' hover providers asked now
        self._goto_run: ProviderRun | None = None  # … their definition providers
        self._ws_query: str | None = None
        self._ws_rows: list[tuple[QuickItem, Match | None]] = []
        self._ws_timer: Cancellable | None = None
        self._ws_future: concurrent.futures.Future[Any] | None = None

    # -- plumbing ---------------------------------------------------------------------------
    def _doc(self, view: EditorView | None) -> ViewDoc | None:
        return view.lsp_doc if view is not None else None

    def _when_done(
        self,
        fut: concurrent.futures.Future[Any],
        ok: Callable[[Any], None],
        what: str,
        *,
        quiet: bool = False,
    ) -> None:
        def done(f: concurrent.futures.Future[Any]) -> None:
            if f.cancelled():
                return
            exc = f.exception()

            def run() -> None:
                if not self.frame:
                    return
                if exc is not None:
                    if not quiet:
                        self._report(what, exc)
                    return
                try:
                    ok(f.result())
                except Exception as e:
                    # never silent: "Format" doing nothing at all was the only sign before
                    log.exception("%s: handling the result failed", what)
                    if not quiet:
                        self.frame.set_status_message(f"{what} failed: {e}")

            self.frame.app.dispatcher.post(run)

        fut.add_done_callback(done)

    def _note_starting(self, doc: ViewDoc) -> None:
        """An explicit request while the server is still starting waits for it (in the
        manager, never on the GUI thread): say so instead of looking unresponsive."""
        names = doc.project.starting()
        if names:
            self.frame.set_status_message(
                f"{', '.join(names)} is starting — the answer follows when it is ready"
            )

    def _report(self, what: str, exc: BaseException) -> None:
        if isinstance(exc, TimeoutError):
            msg = f"{what}: the language server did not answer in time"
        elif isinstance(exc, ConnectionError):
            msg = f"{what}: the language server is not running"
        else:
            msg = f"{what}: {getattr(exc, 'message', None) or exc}"
        log.info(msg)
        self.frame.set_status_message(msg)

    def view_attached(self, view: EditorView) -> None:
        self.bind_hover(view)

    def view_detached(self, view: EditorView) -> None:
        if not view:
            return
        self.unbind_hover(view)
        if self._hover_view is view:
            self.hide_hover()
        if self._busy_for(view):
            self.dismiss()

    def bind_hover(self, view: EditorView) -> None:
        """Mouse dwell → :meth:`hover` (a language server's tab, or one a plugin's hover
        provider applies to); idempotent."""
        if view.hover_bound:
            return
        view.hover_bound = True
        delay = int(self.frame.app.settings.get("lsp.hover_delay_ms", 500) or 0)
        if delay:
            view.acquire_dwell("lsp", delay)
        view.Bind(stc.EVT_STC_DWELLSTART, self._on_dwell_start)
        view.Bind(stc.EVT_STC_DWELLEND, self._on_dwell_end)
        view.Bind(wx.EVT_KILL_FOCUS, self._on_kill_focus)
        view.Bind(wx.EVT_LEAVE_WINDOW, self._on_leave)

    def unbind_hover(self, view: EditorView) -> None:
        if not view or not view.hover_bound:
            return
        view.hover_bound = False
        view.release_dwell("lsp")
        view.Unbind(stc.EVT_STC_DWELLSTART, handler=self._on_dwell_start)
        view.Unbind(stc.EVT_STC_DWELLEND, handler=self._on_dwell_end)
        view.Unbind(wx.EVT_KILL_FOCUS, handler=self._on_kill_focus)
        view.Unbind(wx.EVT_LEAVE_WINDOW, handler=self._on_leave)
        if self._hover_view is view:
            self.hide_hover()

    def dismiss(self) -> None:
        """Close the completion popup and the signature tip."""
        self._dismiss_completion()
        if self._sig is not None:
            view = self._sig[0]
            self._sig = None
            if view:
                tips.hide(view)

    def hide_hover(self) -> None:
        self._dwell += 1
        self._cancel_hover_run()
        view = self._hover_view
        self._hover_view = None
        if view and (self._sig is None or self._sig[0] is not view):
            tips.hide(view)

    def _on_leave(self, evt: wx.MouseEvent) -> None:
        evt.Skip()
        self.hide_hover()

    def apply_theme(self, theme: Any) -> None:
        if self._popup is not None and self._popup:
            self._popup.apply_theme(theme)

    # -- typing -----------------------------------------------------------------------------
    def char_typed(self, view: EditorView, key: int) -> None:
        """A character typed in ``view`` (``LspBridge.char_typed``): completion and
        signature help triggers of its language server, and of the plugins' completion
        providers (API 1.3.0)."""
        if key <= 0:
            return
        doc = self._doc(view)
        entries = self.bridge.plugin_providers("completion", view)
        if doc is None and not entries:
            if self._busy_for(view):
                self._dismiss_completion()  # the providers went away meanwhile
            return
        ch = chr(key)
        comp_chars: frozenset[str] = frozenset()
        sig_chars: frozenset[str] = frozenset()
        if doc is not None:
            comp_chars, sig_chars = doc.manager.trigger_characters(doc.language)
        triggers = ch in comp_chars or any(ch in e.trigger_characters for e in entries)
        if self._busy_for(view) and not is_word_char(ch) and not triggers:
            self._dismiss_completion()
        if triggers:
            self.complete(view, trigger=ch)
        elif (
            is_word_char(ch)
            and self._comp is None
            and bool(self.frame.app.settings.get("lsp.auto_complete", True))
        ):
            line = view.LineFromPosition(view.GetCurrentPos())
            col = view.GetCurrentPos() - view.PositionFromLine(line)
            _, prefix = word_prefix(line_text(view, line), col)
            if len(prefix) == 1 and not prefix.isdigit():
                self.complete(view, auto=True)
        if doc is None:
            return
        if ch in sig_chars:
            self.signature_help(view, trigger=ch)
        elif ch == ")" and self._sig is not None and self._sig[0] is view:
            self.signature_help(view, retrigger=True)

    def text_changed(self, view: EditorView) -> None:
        if self._comp is not None and self._comp.view is view:
            self.frame.app.dispatcher.post_latest(("lsp-refilter", id(view)), self._refilter)

    def caret_moved(self, view: EditorView) -> None:
        req = self._request
        if req is not None and req.view is view:
            pos = view.pos_of(view.GetCurrentPos())
            if pos.line != req.line or pos.col < req.start_col or view.GetSelections() > 1:
                self._dismiss_completion()  # left the word: the list and the request end
            else:
                comp = self._comp
                if comp is not None and comp.view is view and comp.counter != view.change_counter:
                    # typed on (also where no language server reports edits): filter again
                    self.frame.app.dispatcher.post_latest(
                        ("lsp-refilter", id(view)), self._refilter
                    )
        if self._hover_view is view:
            self.hide_hover()
        if self._sig is not None and self._sig[0] is view:
            caret = view.GetCurrentPos()
            if view.LineFromPosition(caret) != self._sig[1] or caret < self._sig[2]:
                self._sig = None
                tips.hide(view)

    def _on_kill_focus(self, evt: wx.FocusEvent) -> None:
        evt.Skip()
        self.hide_hover()
        self.frame.app.dispatcher.post(self._maybe_dismiss_on_focus)

    def _maybe_dismiss_on_focus(self) -> None:
        if not self.frame:
            return
        focus = wx.Window.FindFocus()
        req = self._request
        if (
            req is not None
            and focus is not req.view
            and (focus is None or focus.GetTopLevelParent() is not self._popup)
        ):
            self._dismiss_completion()

    # -- completion -------------------------------------------------------------------------
    def popup(self, view: EditorView | None = None) -> CompletionPopup:
        """The completion list; with ``view``, owned by the window showing it (a floating
        window's list must not open behind it), re-created when that window changed."""
        host = view.GetTopLevelParent() if view else None
        if self._popup is not None and self._popup and host and self._popup.GetParent() is not host:
            self._popup.Destroy()
            self._popup = None
        if self._popup is None or not self._popup:
            self._popup = CompletionPopup(host or self.frame, self.frame.app.theme)
            self._popup.on_accept = self._accept
            self._popup.on_selection_changed = self._selection_changed
        return self._popup

    def completion_visible(self) -> bool:
        return self._popup is not None and bool(self._popup) and self._popup.visible

    def _busy_for(self, view: EditorView) -> bool:
        """A completion request (and maybe its list) of ``view`` is alive."""
        return self._request is not None and self._request.view is view

    def complete(self, view: EditorView, *, trigger: str | None = None, auto: bool = False) -> None:
        """Ask for completions at the caret: the language server and the plugins'
        completion providers for this tab — after a ``trigger`` character only those that
        declared it. ``auto``: typing started a word (quiet when nothing comes). While the
        language server's list is incomplete only the server is asked again (the plugins'
        items stay)."""
        doc = self._doc(view)
        entries = self.bridge.plugin_providers("completion", view)
        if trigger is not None:
            ask_lsp = doc is not None and trigger in doc.manager.trigger_characters(doc.language)[0]
            entries = [e for e in entries if trigger in e.trigger_characters]
        else:
            ask_lsp = doc is not None
        if not ask_lsp and not entries:
            if not auto and trigger is None:
                self.frame.set_status_message("No language server for this tab")
            return
        if doc is not None and ask_lsp and not auto and trigger is None:
            self._note_starting(doc)
        caret = view.pos_of(view.GetCurrentPos())
        old, comp = self._request, self._comp
        rerequest = (
            trigger is None
            and ask_lsp
            and old is not None
            and old.view is view
            and comp is not None
            and comp.request is old
            and old.lsp.is_incomplete
        )
        if rerequest:
            assert old is not None
            req = old
            entries = []  # the plugins' lists are complete: only filtered
        else:
            self._dismiss_completion()
            start_col, _ = word_prefix(line_text(view, caret.line), caret.col)
            if trigger:
                start_col = max(start_col, caret.col)
            req = _Request(view, caret.line, start_col, trigger, not auto and trigger is None)
            self._request = req
        if doc is not None and ask_lsp:
            self._ask_lsp(req, doc, caret, trigger, incomplete=rerequest)
        if entries:
            self._ask_plugins(req, entries)

    def _ask_lsp(
        self, req: _Request, doc: ViewDoc, caret: Pos, trigger: str | None, *, incomplete: bool
    ) -> None:
        if self._comp_future is not None:
            self._comp_future.cancel()
        self._generation += 1
        gen = self._generation
        context: dict[str, Any] = (
            {"triggerKind": 2, "triggerCharacter": trigger} if trigger else {"triggerKind": 1}
        )
        if incomplete:
            context = {"triggerKind": 3}
        view = req.view
        line_len = len(line_text(view, caret.line).encode("utf-8"))
        req.lsp_asked = (view.change_counter, caret.col)
        fut = doc.manager.completion(doc.uri, _pos(caret), context)
        self._comp_future = fut
        req.lsp_waiting = True

        def arrived(result: Any, exc: BaseException | None) -> None:
            if gen != self._generation or self._request is not req:
                return
            self._comp_future = None
            req.lsp_waiting = False
            req.lsp_exc = exc
            req.lsp = completion_list_from_lsp(result) if exc is None else CompletionList()
            req.lsp_line_len = line_len  # the items' ranges refer to that line
            self._update(req)

        self._settled(fut, arrived)

    def _ask_plugins(self, req: _Request, entries: list[Any]) -> None:
        """Run the plugins' providers ``entries`` for ``req``; each answer joins the list
        as it arrives."""
        from untitled3000.ui.plugins.wx_api import to_char

        view = req.view
        offset = view.GetCurrentPos()
        here = to_char(view, offset)
        line = view.LineFromPosition(offset)
        text = line_text(view, line)
        line_start = to_char(view, view.PositionFromLine(line))
        host = self.frame.app.plugins

        def answered(answer: Any) -> None:
            if self._request is not req:
                return
            entry = answer.entry
            items: list[CompletionItem] = []
            for it in answer.value:
                columns = None
                r = it.replace
                if r is not None:
                    columns = replace_columns(
                        r.begin, r.end, pos=here, line_start=line_start, line_text=text
                    )
                    if columns is None:
                        host.note_provider(
                            entry,
                            "replace",
                            f"{it.label!r}: replace {r!r} is not on the caret's line around "
                            f"{here} — the word before the caret is replaced instead (logged "
                            "once)",
                        )
                items.append(
                    plugin_completion(
                        label=it.label,
                        kind=it.kind,
                        detail=it.detail,
                        documentation=it.documentation,
                        insert_text=it.insert_text,
                        sort_text=it.sort_text,
                        filter_text=it.filter_text,
                        line=line,
                        columns=columns,
                        source=entry.label or entry.plugin,
                    )
                )
            req.plugins[entry.seq] = (entry.plugin, tuple(items))
            self._update(req)

        def finished(_answers: list[Any]) -> None:
            if self._request is not req or req.run is not run:
                return
            req.run = None
            self._update(req)

        run = host.provider_run(entries, view, here, finished, answered)
        req.run = run
        run.start()

    def _update(self, req: _Request) -> None:
        """An answer for ``req`` arrived: show the merged list, or say there is none once
        every source answered."""
        if self._request is not req:
            return
        view = req.view
        if not view or self.frame.active_view() is not view:
            return
        clist = req.merged()
        comp = self._comp
        if comp is not None and comp.request is req:
            comp.clist, comp.filter = clist, CompletionFilter(clist)
            self._refilter()
            return
        if not clist.items:
            if req.waiting:
                return
            if req.explicit:
                if req.lsp_exc is not None:
                    self._report("Completion", req.lsp_exc)
                else:
                    self.frame.set_status_message("No completions")
            self._dismiss_completion()
            return
        if req.lsp_exc is not None:
            log.info("completion: %s", req.lsp_exc)
        self._comp = _Completion(view, clist, CompletionFilter(clist), req.line, req.start_col, req)
        self._refilter()

    def _refilter(self) -> None:
        comp = self._comp
        if comp is None:
            return
        view = comp.view
        if not view or self.frame.active_view() is not view:
            self._dismiss_completion()
            return
        caret = view.pos_of(view.GetCurrentPos())
        if caret.line != comp.line or caret.col < comp.start_col:
            self._dismiss_completion()
            return
        comp.counter = view.change_counter
        text = line_text(view, caret.line)
        res = comp.filter.filter(text, caret, limit=MAX_ROWS)
        if (
            res.rerequest
            and caret.col > comp.start_col
            and comp.request.lsp_asked != (view.change_counter, caret.col)
        ):
            # incomplete list, typed on since it was asked for: ask again with what was
            # typed so far (keeps the popup open)
            self.complete(view, auto=True)
        if not res.matches:
            if not res.rerequest and not comp.request.waiting:
                self._dismiss_completion(keep_session=False)
            else:
                self.popup().dismiss()  # more is on its way: keep the request
            return
        rows = [
            PopupRow(
                label=m.item.label,
                detail=m.item.label_detail or m.item.detail,
                kind=m.item.kind_label,
                positions=tuple(m.positions),
                deprecated=m.item.deprecated,
                payload=m.item,
            )
            for m in res.matches
        ]
        anchor = view.PositionFromLine(caret.line) + comp.start_col
        self.popup(view).show_rows(view, anchor, rows, selected=res.selected)

    def _dismiss_completion(self, *, keep_session: bool = False) -> None:
        if self._popup is not None and self._popup:
            self._popup.dismiss()
        if not keep_session:
            self._comp = None
            if self._comp_future is not None:
                self._comp_future.cancel()
                self._comp_future = None
            self._generation += 1
            req, self._request = self._request, None
            if req is not None and req.run is not None:
                run, req.run = req.run, None
                run.cancel()  # a provider's coroutine still running is cancelled

    def completion_move(self, delta: int) -> None:
        if self.completion_visible():
            p = self.popup()
            if abs(delta) > 1:
                p.page(1 if delta > 0 else -1)
            else:
                p.move(delta)

    def completion_accept(self) -> None:
        if self.completion_visible():
            self.popup().accept()

    def completion_cancel(self) -> None:
        self._dismiss_completion()

    def _accept(self, row: PopupRow) -> None:
        comp = self._comp
        item: CompletionItem = row.payload
        if comp is None:
            return
        view = comp.view
        self._dismiss_completion()
        if not view:
            return
        caret = view.pos_of(view.GetCurrentPos())
        if item.source:  # a plugin's: its whole replace region
            edit = plugin_completion_edit(item, line_text(view, caret.line), caret)
        else:  # the range refers to the line as it was asked for: typing since moved its end
            edit = completion_edit(
                item,
                line_text(view, caret.line),
                caret,
                asked_line_len=comp.request.lsp_line_len,
            )
        main = TextEdit(edit.range, edit.text)
        try:
            reps = to_replacements(view, [main, *edit.additional_edits])
        except ValueError:  # overlapping additional edits: apply just the completion
            reps = to_replacements(view, [main])
        main_start = view.offset_of(edit.range.start)
        shift = sum(len(t.encode()) - (e - s) for s, e, t in reps if s < main_start)
        with view.undo_group():
            for s, e, t in reps:
                view.SetTargetRange(s, e)
                view.ReplaceTarget(t)
        base = main_start + shift
        if edit.selection is not None:
            view.set_selections([(base + edit.selection[0], base + edit.selection[1])])
        else:
            view.set_selections([(base + edit.caret, base + edit.caret)])
        view.EnsureCaretVisible()
        doc = self._doc(view)
        raw = item.raw if isinstance(item.raw, dict) and not item.source else {}
        command = raw.get("command")
        if doc is not None and isinstance(command, dict) and command.get("command"):
            fut = doc.manager.execute_command(command["command"], command.get("arguments"))
            self._when_done(fut, lambda _: None, "Completion command", quiet=True)
        if edit.text.endswith("(") or edit.text.endswith("()"):
            self.signature_help(view)

    def _selection_changed(self, row: PopupRow | None) -> None:
        if self._doc_timer is not None:
            self._doc_timer.cancel()
        if row is None:
            return
        self._doc_timer = self.frame.app.dispatcher.call_later(
            DOC_DELAY, lambda: self._show_doc(row)
        )

    def _show_doc(self, row: PopupRow) -> None:
        self._doc_timer = None
        comp = self._comp
        if comp is None or not self.completion_visible():
            return
        item: CompletionItem = row.payload
        text = self._doc_text(item)
        self.popup().set_doc(text)
        doc = self._doc(comp.view)
        raw = item.raw
        if doc is None or item.source or not isinstance(raw, dict) or raw.get("documentation"):
            return  # a plugin's item is complete; the server resolves only its own
        if self._doc_future is not None:
            self._doc_future.cancel()
        fut = doc.manager.completion_resolve(raw)
        self._doc_future = fut

        def resolved(result: Any) -> None:
            if (
                not result
                or not self.completion_visible()
                or self.popup().selected_row() is not row
            ):
                return
            full = completion_item_from_lsp(result, item.index)
            self.popup().set_doc(self._doc_text(full))

        self._when_done(fut, resolved, "Completion details", quiet=True)

    @staticmethod
    def _doc_text(item: CompletionItem) -> str:
        parts = []
        if item.detail and item.detail != item.label:
            parts.append(item.detail)
        body = item.documentation_text(max_width=90, max_lines=12)
        if body:
            parts.append(body)
        if item.source:
            parts.append(f"— {item.source}")  # the plugin that offered it
        return "\n".join(parts)

    # -- signature help ---------------------------------------------------------------------
    def signature_help(
        self, view: EditorView, *, trigger: str | None = None, retrigger: bool = False
    ) -> None:
        doc = self._doc(view)
        if doc is None:
            return
        caret_offset = view.GetCurrentPos()
        caret = view.pos_of(caret_offset)
        context: dict[str, Any] = {
            "triggerKind": 2 if trigger else 1,
            "isRetrigger": retrigger or self._sig is not None,
        }
        if trigger:
            context["triggerCharacter"] = trigger
        fut = doc.manager.signature_help(doc.uri, _pos(caret), context)
        self._sig_seq += 1
        seq = self._sig_seq

        def arrived(result: Any) -> None:
            if seq != self._sig_seq:
                return  # a newer request's answer counts (answers may come out of order)
            if not view or self.frame.active_view() is not view:
                return
            st = signature_help_text(result, max_width=100, max_lines=12) if result else None
            if st is None:
                if self._sig is not None and self._sig[0] is view:
                    self._sig = None
                    tips.hide(view)
                return
            start = self._sig[2] if self._sig is not None and self._sig[0] is view else caret_offset
            self._sig = (view, caret.line, start)
            tips.show(view, view.GetCurrentPos(), st.text, st.highlight_chars)

        self._when_done(fut, arrived, "Signature help", quiet=trigger is not None)

    # -- hover ------------------------------------------------------------------------------
    def _on_dwell_start(self, evt: stc.StyledTextEvent) -> None:
        evt.Skip()
        view: Any = evt.GetEventObject()
        pos = evt.GetPosition()
        self._dwell += 1
        if pos < 0 or self.completion_visible() or self._sig is not None:
            return
        self.hover(view, pos, mouse=True)

    def _on_dwell_end(self, evt: stc.StyledTextEvent) -> None:
        evt.Skip()
        self._dwell += 1  # the mouse moved: answers still on their way must not show
        self._cancel_hover_run()
        view: Any = evt.GetEventObject()
        if self._hover_view is view and self._sig is None:
            self._hover_view = None
            tips.hide(view)

    def _stamp(self, view: EditorView, mouse: bool) -> Stamp:
        """What an answer must still match: the tab, its text and the caret (a command) or
        the mouse (hovering)."""
        anchor = self._dwell if mouse else view.GetCurrentPos()
        return Stamp(view.buffer.id, view.change_counter, anchor)

    def _settled(
        self,
        fut: concurrent.futures.Future[Any],
        cb: Callable[[Any, BaseException | None], None],
    ) -> None:
        """``cb(result, exception)`` on the GUI thread once ``fut`` is done (not when it
        was cancelled)."""

        def done(f: concurrent.futures.Future[Any]) -> None:
            if f.cancelled():
                return
            exc = f.exception()
            result = f.result() if exc is None else None

            def run() -> None:
                if not self.frame:
                    return
                try:
                    cb(result, exc)
                except Exception:
                    log.exception("handling a language server answer failed")

            self.frame.app.dispatcher.post(run)

        fut.add_done_callback(done)

    def _plugin_run(
        self,
        entries: list[Any],
        view: EditorView,
        offset: int,
        on_done: Callable[[list[Any]], None],
    ) -> ProviderRun:
        """Ask the plugins' providers ``entries`` about byte ``offset`` (not started)."""
        from untitled3000.ui.plugins.wx_api import to_char

        return self.frame.app.plugins.provider_run(entries, view, to_char(view, offset), on_done)

    def _cancel_hover_run(self) -> None:
        run, self._hover_run = self._hover_run, None
        if run is not None:
            run.cancel()

    def hover(self, view: EditorView, offset: int | None = None, *, mouse: bool = False) -> None:
        """The hover tip at ``offset`` (default: the caret): problems there, the language
        server's hover and the plugins' hover providers (API 1.2.0), merged."""
        doc = self._doc(view)
        offset = view.GetCurrentPos() if offset is None else offset
        pos = view.pos_of(offset)
        diag_lines = [_diagnostic_line(d) for d in self.bridge.diagnostics_at(view, pos)]
        entries = self.bridge.plugin_providers("hover", view)
        if doc is None and not entries:
            if diag_lines:
                self._show_hover(view, offset, "\n".join(diag_lines))
            elif not mouse:
                self.frame.set_status_message("No language server for this tab")
            return
        if doc is not None and not mouse:
            self._note_starting(doc)
        self._cancel_hover_run()
        stamp = self._stamp(view, mouse)
        waiting = {"lsp": doc is not None, "plugins": bool(entries)}
        got: dict[str, Any] = {"lsp": None, "exc": None, "answers": []}

        def finish() -> None:
            if any(waiting.values()) or not view or is_stale(stamp, self._stamp(view, mouse)):
                return
            if mouse and self.frame.active_view() is not view:
                return  # another tab: don't leave a stray tip behind
            result, exc = got["lsp"], got["exc"]
            lsp_text = to_plain_text(result, max_width=100, max_lines=25) if result else ""
            parts, anchor = self._hover_parts(view, got["answers"], offset)
            text = merge_hovers(lsp_text, parts)
            body = [p for p in ("\n".join(diag_lines), text) if p]
            if exc is not None and (body or mouse):
                log.info("hover: %s", exc)
            if body:
                at = anchor if anchor is not None and not lsp_text else offset
                self._show_hover(view, at, "\n\n".join(body))
            elif not mouse:
                if exc is not None:
                    self._report("Hover", exc)
                else:
                    self.frame.set_status_message("No information at the caret")

        if doc is not None:

            def lsp_done(result: Any, exc: BaseException | None) -> None:
                waiting["lsp"] = False
                got["lsp"], got["exc"] = result, exc
                finish()

            self._settled(doc.manager.hover(doc.uri, _pos(pos)), lsp_done)
        if entries:

            def plugins_done(answers: list[Any]) -> None:
                if self._hover_run is run:
                    self._hover_run = None
                waiting["plugins"] = False
                got["answers"] = answers
                finish()

            run = self._plugin_run(entries, view, offset, plugins_done)
            self._hover_run = run
            run.start()

    def _hover_parts(
        self, view: EditorView, answers: Sequence[Any], offset: int
    ) -> tuple[list[HoverPart], int | None]:
        """The plugins' hovers as plain text, and where the tip goes: the start of the
        first ``region`` around the hovered position (byte offset; None: none given)."""
        if not answers:
            return [], None
        from untitled3000.ui.plugins.wx_api import to_byte, to_char

        here = to_char(view, offset)
        parts: list[HoverPart] = []
        anchor: int | None = None
        for a in answers:
            hover = a.value
            text = to_plain_text(
                {"kind": "markdown", "value": hover.markdown}, max_width=100, max_lines=25
            )
            parts.append(HoverPart(a.entry.plugin, text, a.entry.label, a.entry.seq))
            r = hover.region
            if anchor is None and r is not None and text.strip() and r.begin <= here <= r.end:
                anchor = to_byte(view, r.begin)
        return parts, anchor

    def _show_hover(self, view: EditorView, offset: int, text: str) -> None:
        if self.completion_visible() or (self._sig is not None and self._sig[0] is view):
            return
        self._hover_view = view
        self._hover_text = text
        debug = getattr(self.frame, "debug", None)
        value = debug.hover_prefix(view) if debug is not None else ""
        tips.show(view, offset, f"{value}\n\n{text}" if value else text)  # debugger value first

    def hover_text_for(self, view: EditorView) -> str:
        """The language server's hover text shown in ``view`` now (debugger hover hook)."""
        return self._hover_text if self._hover_view is view else ""

    # -- navigation -------------------------------------------------------------------------
    def goto(self, view: EditorView, kind: str = "definition") -> None:
        """Jump to the ``kind`` (definition, declaration …) of the symbol at the caret; for
        definitions the plugins' providers (API 1.2.0) are asked too and their targets
        merged with the language server's. Answers are dropped once the caret moved, the
        text changed or another tab became active."""
        doc = self._doc(view)
        entries = self.bridge.plugin_providers("definition", view) if kind == "definition" else []
        if doc is None and not entries:
            self.frame.set_status_message("No language server for this tab")
            return
        if doc is not None:
            self._note_starting(doc)
        offset = view.GetCurrentPos()
        label = kind.replace("_", " ")
        stamp = self._stamp(view, False)
        if self._goto_run is not None:
            self._goto_run.cancel()
            self._goto_run = None
        waiting = {"lsp": doc is not None, "plugins": bool(entries)}
        got: dict[str, Any] = {"lsp": None, "exc": None, "answers": []}

        def finish() -> None:
            if any(waiting.values()) or not view or is_stale(stamp, self._stamp(view, False)):
                return
            if self.frame.active_view() is not view:
                return
            exc = got["exc"]
            plugin_targets = [
                Target(
                    str(loc.path),
                    loc.line,
                    loc.column,
                    loc.title,
                    a.entry.plugin,
                    a.entry.seq,
                    ("chars", loc.path, loc.line, loc.column),
                )
                for a in got["answers"]
                for loc in a.value
            ]
            targets = merge_targets(
                self._lsp_targets(got["lsp"] or []),
                plugin_targets,
                case_sensitive=os.name != "nt",
            )
            if exc is not None and not targets:
                self._report(label.title(), exc)
                return
            if exc is not None:
                log.info("%s: %s", label, exc)
            self._show_targets(targets, f"No {label} found", label)

        if doc is not None:

            def lsp_done(result: Any, exc: BaseException | None) -> None:
                waiting["lsp"] = False
                got["lsp"], got["exc"] = result, exc
                finish()

            request = getattr(doc.manager, kind)
            self._settled(request(doc.uri, _pos(view.pos_of(offset))), lsp_done)
        if entries:

            def plugins_done(answers: list[Any]) -> None:
                if self._goto_run is run:
                    self._goto_run = None
                waiting["plugins"] = False
                got["answers"] = answers
                finish()

            run = self._plugin_run(entries, view, offset, plugins_done)
            self._goto_run = run
            run.start()

    def references(self, view: EditorView) -> None:
        doc = self._doc(view)
        if doc is None:
            self.frame.set_status_message("No language server for this tab")
            return
        self._note_starting(doc)
        pos = view.pos_of(view.GetCurrentPos())
        fut = doc.manager.references(doc.uri, _pos(pos), True)
        self._when_done(
            fut,
            lambda locs: self._show_locations(locs, "No references found", "references"),
            "References",
        )

    def _location_rows(self, locations: Sequence[Any]) -> list[tuple[Path, Span]]:
        out: list[tuple[Path, Span]] = []
        for loc in locations or []:
            path = uri_to_path(loc.get("uri", ""))
            if path is not None:
                out.append((path, span_from_lsp(loc.get("range"))))
        return out

    def _lsp_targets(self, locations: Sequence[Any]) -> list[Target]:
        return [
            Target(
                str(path),
                span.start.line,
                span.start.col,
                payload=("pos", path, span.start, span.end),
            )
            for path, span in self._location_rows(locations)
        ]

    def _show_locations(self, locations: Sequence[Any], empty: str, what: str) -> None:
        self._show_targets(self._lsp_targets(locations), empty, what)

    def _show_targets(self, targets: Sequence[Target], empty: str, what: str) -> None:
        """None → ``empty`` in the status bar; one → open it; several → a list with
        preview (a plugin's ``title`` first, the place as its hint)."""
        if not targets:
            self.frame.set_status_message(empty)
            return
        if len(targets) == 1:
            self._jump(targets[0].payload)
            return
        items: list[QuickItem] = []
        for t in targets:
            path = t.payload[1]
            where = f"{self._rel(path)}:{t.line + 1}"
            if t.title:
                items.append(QuickItem(t.title, where, t.payload))
            else:
                items.append(QuickItem(where, self._line_preview(path, t.line), t.payload))
        self._pick(items, f"{len(items)} {what}")

    def _jump(self, payload: tuple[Any, ...]) -> None:
        """Open a target: ``("pos", path, start, end)`` (a language server's, UTF-8 columns)
        or ``("chars", path, line, column)`` (a plugin's, character column)."""
        if payload[0] == "pos":
            _, path, a, b = payload
            self.frame.open_at(path, a, b)
            return

        def arrive(v: EditorView) -> None:
            _select_payload(v, payload)
            v.SetFocus()

        self.frame.open_file(Path(payload[1]), then=arrive)

    def _pick(self, items: list[QuickItem], placeholder: str) -> None:
        frame = self.frame
        origin = frame.active_view()
        state = (origin, origin.selections(), origin.GetFirstVisibleLine()) if origin else None

        def preview(item: QuickItem | None) -> None:
            if item is None or item.payload is None or item.payload[0] not in ("pos", "chars"):
                return
            payload = item.payload
            frame.open_preview(Path(payload[1]), then=lambda v: _select_payload(v, payload))

        def chosen(item: QuickItem) -> None:
            if item.payload is None:
                return
            payload = item.payload

            def arrive(v: EditorView) -> None:
                _select_payload(v, payload)
                v.SetFocus()

            frame.commit_preview(Path(payload[1]), then=arrive)

        def cancelled() -> None:
            frame.close_preview()
            if state is not None and state[0]:
                view, sels, top = state
                frame.focus_view(view)
                view.set_selections(sels)
                view.SetFirstVisibleLine(top)

        frame.quick_panel().show(
            items, chosen, placeholder=placeholder, on_highlight=preview, on_cancel=cancelled
        )

    def _rel(self, path: Path) -> str:
        root = self.frame.project_root
        if root is not None:
            try:
                return str(path.relative_to(root))
            except ValueError:
                pass
        return str(path)

    def _line_preview(self, path: Path, line: int) -> str:
        for view in self.frame.all_views():
            if view.buffer.path == path:
                return line_text(view, line).strip()[:80]
        return ""

    # -- C / C++: header ↔ source -----------------------------------------------------------
    def switch_header_source(self, view: EditorView) -> None:
        """Open the header of a source file (or the source of a header): clangd's answer
        first; without one (no server, no answer, error) a file of the same name next to it
        or in the paired folder (``include`` ↔ ``src``)."""
        path = view.buffer.path
        if path is None:
            self.frame.set_status_message("Switch header/source: save the file first")
            return
        doc = self._doc(view)
        if doc is None:
            self._switch_by_name(path)
            return
        fut = doc.manager.switch_source_header(doc.uri)

        def done(f: concurrent.futures.Future[Any]) -> None:
            if f.cancelled():
                return
            uri = f.result() if f.exception() is None else None
            if f.exception() is not None:
                log.info("switchSourceHeader failed: %s", f.exception())

            def run() -> None:
                if not self.frame:
                    return
                target = uri_to_path(uri) if isinstance(uri, str) else None
                if target is not None:
                    self.frame.open_file(target)
                else:
                    self._switch_by_name(path)

            self.frame.app.dispatcher.post(run)

        fut.add_done_callback(done)

    def _switch_by_name(self, path: Path) -> None:
        from untitled3000.core.async_bridge import run_async
        from untitled3000.core.cpp import counterpart_candidates, find_counterpart

        if not counterpart_candidates(path):
            self.frame.set_status_message("Switch header/source: not a C / C++ file")
            return

        async def work() -> Path | None:
            import asyncio

            return await asyncio.get_running_loop().run_in_executor(None, find_counterpart, path)

        def found(target: Path | None) -> None:
            if not self.frame:
                return
            if target is None:
                self.frame.set_status_message(f"No header / source file found for {path.name}")
            else:
                self.frame.open_file(target)

        app = self.frame.app
        run_async(app.runtime, app.dispatcher, work(), on_done=found)

    # -- rename -----------------------------------------------------------------------------
    def rename(self, view: EditorView) -> None:
        doc = self._doc(view)
        if doc is None:
            self.frame.set_status_message("No language server for this tab")
            return
        self._note_starting(doc)
        snapshot = self.snapshot()  # the edit must fit the text as it is now
        caret = view.GetCurrentPos()
        pos = view.pos_of(caret)
        fut = doc.manager.prepare_rename(doc.uri, _pos(pos))

        def prepared(result: Any) -> None:
            if not view:
                return
            if result is None:
                self.frame.set_status_message("Nothing to rename here")
                return
            placeholder = ""
            if isinstance(result, dict) and "placeholder" in result:
                placeholder = str(result["placeholder"])
            elif isinstance(result, dict) and "start" in result:
                span = span_from_lsp(result)
                placeholder = view.GetTextRange(
                    view.offset_of(span.start), view.offset_of(span.end)
                )
            if not placeholder:
                start = view.WordStartPosition(caret, True)
                end = view.WordEndPosition(caret, True)
                placeholder = view.GetTextRange(start, end)
            with wx.TextEntryDialog(self.frame, "New name:", "Rename Symbol", placeholder) as dlg:
                if dlg.ShowModal() != wx.ID_OK:
                    return
                new_name = dlg.GetValue().strip()
            if not new_name or new_name == placeholder:
                return
            fut2 = doc.manager.rename(doc.uri, _pos(pos), new_name)

            def renamed(edit: Any) -> None:
                if not edit:
                    self.frame.set_status_message("The language server made no changes")
                    return

                def done(ok: bool, failure: str | None, files: int) -> None:
                    if ok and self.frame:
                        self.frame.set_status_message(f"Renamed to {new_name} in {files} file(s)")
                    else:
                        self._edit_failed("Rename", failure)

                self.apply_workspace_edit(
                    edit, root=doc.project.root, snapshot=snapshot, on_done=done
                )

            self._when_done(fut2, renamed, "Rename")

        self._when_done(fut, prepared, "Rename")

    # -- formatting -------------------------------------------------------------------------
    def format(self, view: EditorView, *, selection: bool = False) -> None:
        doc = self._doc(view)
        if doc is None:
            self.frame.set_status_message("No language server for this tab")
            return
        self._note_starting(doc)
        options = {"tabSize": view.GetTabWidth(), "insertSpaces": not view.GetUseTabs()}
        counter = view.change_counter
        if selection and view.GetSelectionStart() != view.GetSelectionEnd():
            rng = _range(view.pos_of(view.GetSelectionStart()), view.pos_of(view.GetSelectionEnd()))
            fut = doc.manager.range_formatting(doc.uri, rng, options)
        else:
            fut = doc.manager.formatting(doc.uri, options)

        def arrived(edits: Any) -> None:
            if not view:
                return
            if view.change_counter != counter:
                self.frame.set_status_message("Formatting skipped: the text changed meanwhile")
                return
            if not edits:
                self.frame.set_status_message("Already formatted")
                return
            apply_replacements(view, to_replacements(view, text_edits_from_lsp(edits)))
            self.frame.set_status_message("Formatted")

        self._when_done(fut, arrived, "Format")

    # -- code actions -----------------------------------------------------------------------
    def code_actions(self, view: EditorView) -> None:
        doc = self._doc(view)
        if doc is None:
            self.frame.set_status_message("No language server for this tab")
            return
        self._note_starting(doc)
        snapshot = self.snapshot()  # the chosen action's edit must fit the text as it is now
        a, b = view.GetSelectionStart(), view.GetSelectionEnd()
        rng = _range(view.pos_of(a), view.pos_of(b))
        fut = doc.manager.code_actions(doc.uri, rng, None)

        def arrived(actions: Any) -> None:
            if not actions:
                self.frame.set_status_message("No code actions here")
                return
            items = [
                QuickItem(
                    str(act.get("title", "?")),
                    str(act.get("kind", "") or ("command" if "command" in act else "")),
                    ("action", act),
                )
                for act in actions
            ]
            preferred = [i for i, it in enumerate(items) if it.payload[1].get("isPreferred")]
            if preferred:
                items.insert(0, items.pop(preferred[0]))
            self.frame.quick_panel().show(
                items,
                lambda it: self._run_action(doc, it.payload[1], snapshot),
                placeholder="Code action",
            )

        self._when_done(fut, arrived, "Code actions")

    def _run_action(
        self, doc: ViewDoc, action: dict[str, Any], snapshot: dict[str, tuple[int, int]]
    ) -> None:
        if isinstance(action.get("command"), str):  # a bare Command
            fut = doc.manager.execute_command(action["command"], action.get("arguments"))
            self._when_done(fut, lambda _: None, "Command")
            return
        if "edit" not in action and "command" not in action and "data" in action:
            fut = doc.manager.code_action_resolve(action)
            self._when_done(
                fut, lambda resolved: self._perform_action(doc, resolved, snapshot), "Action"
            )
            return
        self._perform_action(doc, action, snapshot)

    def _perform_action(
        self, doc: ViewDoc, action: dict[str, Any], snapshot: dict[str, tuple[int, int]]
    ) -> None:
        def run_command() -> None:
            command = action.get("command")
            if isinstance(command, dict) and command.get("command"):
                fut = doc.manager.execute_command(command["command"], command.get("arguments"))
                self._when_done(fut, lambda _: None, "Command")

        edit = action.get("edit")
        if not edit:
            run_command()
            return

        def done(ok: bool, failure: str | None, _files: int) -> None:
            if ok and self.frame:
                run_command()  # the spec: the edit first, then the command
            else:
                self._edit_failed(str(action.get("title", "Code action")), failure)

        self.apply_workspace_edit(edit, root=doc.project.root, snapshot=snapshot, on_done=done)

    def _edit_failed(self, what: str, failure: str | None) -> None:
        """A stale edit is a status message (just run it again); anything else a dialog."""
        if not self.frame:
            return
        if failure is not None and failure.endswith(STALE):
            self.frame.set_status_message(f"{what}: {failure}")
        else:
            self.frame.show_error(f"{what} failed: {failure}")

    # -- problems ---------------------------------------------------------------------------
    def next_problem(self, view: EditorView | None, *, forward: bool = True) -> None:
        frame = self.frame
        # the language servers' problems and the extra stores' (settings, plugins), merged
        store = self.bridge.problem_store()
        if store is None:
            frame.set_status_message("No problems")
            return
        uri = self.bridge.problem_uri(view) if view is not None else None
        if view is not None and uri is not None:
            pos = view.pos_of(view.GetCurrentPos())
            if store.get(uri):
                d = store.next_after(uri, pos) if forward else store.prev_before(uri, pos)
                if d is not None and (d.start != pos or len(store.get(uri)) == 1):
                    self._select_diagnostic(view, d)
                    return
            step = store.next_in_workspace if forward else store.prev_in_workspace
            hit = step(uri, pos)
        else:
            rows = store.problems()
            hit = (rows[0].uri, rows[0].diagnostic) if rows else None
        if hit is None:
            frame.set_status_message("No problems")
            return
        uri, d = hit
        self.bridge.open_uri(uri, d.range.start, d.range.end)

    def _select_diagnostic(self, view: EditorView, d: Any) -> None:
        a, b = view.offset_of(d.range.start), view.offset_of(d.range.end)
        view.EnsureVisibleEnforcePolicy(view.LineFromPosition(a))
        view.set_selections([(a, b)])
        view.EnsureCaretVisible()
        self._hover_view = view
        tips.show(view, a, f"{_SEVERITY_GLYPH.get(int(d.severity), '?')} {d.message}")

    # -- workspace symbols (Goto Anything "#") ---------------------------------------------
    def workspace_symbol_items(
        self, query: str, refresh: Callable[[], None]
    ) -> list[tuple[QuickItem, Match | None]]:
        proj = self.bridge.active_project()
        if proj is None or not proj.docs:
            return [(QuickItem("Workspace symbols need a language server", "", None), None)]
        if query != self._ws_query:
            self._ws_query = query
            if self._ws_timer is not None:
                self._ws_timer.cancel()
            self._ws_timer = self.frame.app.dispatcher.call_later(
                WS_SYMBOL_DELAY, lambda: self._request_ws(proj, query, refresh)
            )
            if not self._ws_rows:
                return [(QuickItem("Searching symbols…", "", None), None)]
        return self._ws_rows or [(QuickItem("No matching symbol", "", None), None)]

    def _request_ws(self, proj: ProjectLsp, query: str, refresh: Callable[[], None]) -> None:
        self._ws_timer = None
        if self._ws_future is not None:
            self._ws_future.cancel()
        fut = proj.manager.workspace_symbols(query)
        self._ws_future = fut

        def arrived(result: Any) -> None:
            if query != self._ws_query:
                return
            rows: list[tuple[QuickItem, Match | None]] = []
            for r in from_workspace_symbols(result)[:300]:
                path = uri_to_path(r.uri)
                if path is None:
                    continue
                span = r.range or Span(Pos(0, 0), Pos(0, 0))
                m = match_prepared(query, prepare(r.name), query.lower()) if query else None
                hint = f"{r.kind_label} · {self._rel(path)}:{span.start.line + 1}"
                rows.append((QuickItem(r.qualified, hint, ("pos", path, span.start, span.end)), m))
            if query:
                rows.sort(key=lambda it: -(it[1].score if it[1] else -1000))
            self._ws_rows = rows
            refresh()

        self._when_done(fut, arrived, "Workspace symbols", quiet=True)

    def reset_workspace_symbols(self) -> None:
        self._ws_query = None
        self._ws_rows = []

    # -- workspace edits --------------------------------------------------------------------
    def apply_edit_request(self, proj: ProjectLsp, req: Any) -> None:
        """A server's ``workspace/applyEdit`` (it waits for the answer)."""

        def done(ok: bool, failure: str | None, _files: int) -> None:
            if not ok:
                log.info("%s: workspace edit not applied: %s", req.server, failure)
                if self.frame:
                    self.frame.set_status_message(f"{req.server}: edit not applied — {failure}")
            req.reply(ok, failure)  # always: the server waits for it

        self.apply_workspace_edit(
            req.edit,
            origin="server",
            root=proj.root,
            stamps=req.stamps,
            title=req.label or req.server,
            on_done=done,
        )

    def snapshot(self) -> dict[str, tuple[int, int]]:
        """``path_key`` → (buffer id, change counter) of every open file, taken when a
        request that may answer with an edit starts: the edit is applied only to tabs that
        still hold that text."""
        return {key: (v.buffer.id, v.change_counter) for key, v in self._open_views().items()}

    def _open_views(self) -> dict[str, EditorView]:
        """Open files of every window, by ``path_key`` (this window's tab first)."""
        out: dict[str, EditorView] = {}
        windows = [self.frame, *(w for w in self.frame.app.windows if w is not self.frame)]
        for w in windows:
            if not w:
                continue
            for v in w.all_views():
                if v and v.buffer.path is not None:
                    out.setdefault(path_key(v.buffer.path), v)
        return out

    def apply_workspace_edit(
        self,
        edit: Any,
        *,
        origin: Origin = "user",
        root: Path | None = None,
        snapshot: dict[str, tuple[int, int]] | None = None,
        stamps: dict[str, int | None] | None = None,
        title: str = "",
        on_done: Callable[[bool, str | None, int], None] | None = None,
    ) -> None:
        """Apply a ``WorkspaceEdit`` as a whole or not at all (``core/workspace_edit.py``):
        open files get one undo step each, closed files inside the project ``root`` are
        edited on disk (read and written off the GUI thread, keeping their encoding and line
        endings; written files are restored when a later one fails).

        ``origin="user"``: rename / a code action the user picked — ``snapshot`` (taken when
        the request started) must still match the touched tabs. ``origin="server"``:
        ``workspace/applyEdit`` — ``stamps`` (from the manager) must match; disk writes need
        a trusted folder. Either origin: several files or ``needsConfirmation`` ask first.
        ``on_done(ok, failure, files)`` runs on the GUI thread, maybe before this returns."""

        def finish(ok: bool, failure: str | None = None, files: int = 0) -> None:
            if on_done is not None:
                on_done(ok, failure, files)

        try:
            plan = plan_workspace_edit(edit)
            targets = file_targets(plan)
        except (ValueError, KeyError, TypeError, EditRefused) as e:
            finish(False, str(e))
            return
        if not targets:
            finish(True)
            return
        views = self._open_views()
        trusted = root is not None and self.frame.app.trust.is_trusted(root)
        reason = refusal(targets, views, root, origin=origin, trusted=trusted)
        if reason is not None:
            log.warning("workspace edit refused (%s): %s", origin, reason)
            finish(False, reason)
            return
        if needs_confirmation(plan, targets, origin):
            from untitled3000.ui import dialogs

            names = "\n".join(f"  {self._rel(t.path)}" for t in targets[:15])
            more = f"\n  … and {len(targets) - 15} more" if len(targets) > 15 else ""
            who = f"{title}: " if title else ""
            notes = [a.label for a in plan.annotations.values() if a.needs_confirmation]
            note = f"\n\n{'; '.join(n for n in notes if n)}" if any(notes) else ""
            question = f"{who}change {len(targets)} file(s)?\n\n{names}{more}{note}"
            if not dialogs.confirm(self.frame, question, action="Apply"):
                finish(False, "declined by the user")
                return
        stale = self._stale_views(targets, views, snapshot, stamps)
        if stale is not None:
            finish(False, stale)
            return
        opened = [(t, views[t.key]) for t in targets if t.key in views]
        closed = [t for t in targets if t.key not in views]
        for t, view in opened:  # overlapping edits fail here, before anything changes
            try:
                to_replacements(view, t.batches[0])
            except ValueError as e:
                finish(False, f"{t.path.name}: {e}")
                return
        taken = {t.key: (view, view.buffer.id, view.change_counter) for t, view in opened}
        if not closed:
            failure = self._apply_to_views(opened)
            finish(failure is None, failure, len(targets))
            return
        if root is None:  # refusal() keeps closed files inside a root
            finish(False, "files that are not open are edited only inside a project")
            return
        self._edit_closed_files(closed, root, opened, taken, finish, len(targets))

    def _stale_views(
        self,
        targets: Sequence[FileTarget],
        views: dict[str, EditorView],
        snapshot: dict[str, tuple[int, int]] | None,
        stamps: dict[str, int | None] | None,
    ) -> str | None:
        """Why the touched tabs no longer hold the text the edit was computed for."""
        stamp_of = {}
        for uri, stamp in (stamps or {}).items():
            path = uri_to_path(uri)
            if path is not None:
                stamp_of[path_key(path)] = stamp
        for t in targets:
            view = views.get(t.key)
            if view is None:
                continue
            if snapshot is not None and t.key in snapshot:
                fresh = snapshot[t.key] == (view.buffer.id, view.change_counter)
            elif stamps is not None and t.key in stamp_of:
                stamp = stamp_of[t.key]
                fresh = stamp is None or stamp == view.change_counter
            else:  # not open when asked: the server meant the file on disk
                fresh = not view.IsModified()
            if not fresh:
                return f"{t.path.name}: {STALE}"
        return None

    def _apply_to_views(self, opened: Sequence[tuple[FileTarget, EditorView]]) -> str | None:
        """Each tab's edits as one undo step; on a failure every tab is undone again."""
        applied: list[EditorView] = []
        for t, view in opened:
            before = view.change_counter
            try:
                with view.undo_group():
                    for batch in t.batches:
                        apply_replacements(view, to_replacements(view, batch))
            except ValueError as e:
                if view.change_counter != before:
                    view.Undo()
                for v in reversed(applied):
                    v.Undo()
                return f"{t.path.name}: {e}"
            if view.change_counter != before:
                applied.append(view)
        return None

    def _edit_closed_files(
        self,
        closed: list[FileTarget],
        root: Path,
        opened: list[tuple[FileTarget, EditorView]],
        taken: dict[str, tuple[EditorView, int, int]],
        finish: Callable[..., None],
        files: int,
    ) -> None:
        """Read and edit the closed files off the GUI thread, then (still fresh) write them,
        then the tabs; a tab that changed meanwhile puts the files back."""
        import asyncio

        from untitled3000.core.async_bridge import run_async

        app = self.frame.app
        fallback = str(app.settings.get("files.fallback_encoding", "system"))
        CLOSED = "the window was closed"

        def still_fresh() -> bool:
            return all(
                bool(v) and (v.buffer.id, v.change_counter) == (bid, n)
                for v, bid, n in taken.values()
            )

        async def prepare() -> list[DiskEdit]:
            loop = asyncio.get_running_loop()
            return await loop.run_in_executor(
                None,
                functools.partial(prepare_disk_edits, closed, root, fallback_encoding=fallback),
            )

        async def write(disk: list[DiskEdit]) -> None:
            await asyncio.get_running_loop().run_in_executor(None, write_disk_edits, disk)

        async def restore(disk: list[DiskEdit]) -> list[Path]:
            return await asyncio.get_running_loop().run_in_executor(None, restore_disk_edits, disk)

        def failed(exc: BaseException) -> None:
            if isinstance(exc, EditRefused):
                finish(False, str(exc))
            else:
                log.error("workspace edit failed", exc_info=exc)
                finish(False, str(exc) or type(exc).__name__)

        def prepared(disk: list[DiskEdit]) -> None:
            if not self.frame:
                finish(False, CLOSED)
                return
            if not still_fresh():
                finish(False, STALE)
                return

            def written(_: None) -> None:
                if not self.frame:
                    failure = CLOSED
                elif not still_fresh():
                    failure = STALE
                else:
                    failure = self._apply_to_views(opened)
                if failure is None:
                    finish(True, None, files)
                    return

                def restored(lost: list[Path]) -> None:
                    extra = f"; could not restore {', '.join(map(str, lost))}" if lost else ""
                    finish(False, failure + extra)

                run_async(
                    app.runtime, app.dispatcher, restore(disk), on_done=restored, on_error=failed
                )

            run_async(app.runtime, app.dispatcher, write(disk), on_done=written, on_error=failed)

        run_async(app.runtime, app.dispatcher, prepare(), on_done=prepared, on_error=failed)


def _diagnostic_line(d: Any) -> str:
    text = f"{_SEVERITY_GLYPH.get(int(d.severity), '?')} {d.message}"
    if d.source:
        code = f"({d.code_text})" if d.code_text else ""
        text += f"  [{d.source}{code}]"
    return text


def _select(view: EditorView, a: Pos, b: Pos) -> None:
    start, end = view.offset_of(a), view.offset_of(b)
    view.EnsureVisibleEnforcePolicy(view.LineFromPosition(start))
    view.set_selections([(start, end)])
    view.VerticalCentreCaret()


def _char_offset(view: EditorView, line: int, column: int) -> int:
    """Byte offset of 0-based ``line`` / character ``column`` (clamped to the text and to
    the line's end)."""
    line = max(0, min(line, view.GetLineCount() - 1))
    start, end = view.PositionFromLine(line), view.GetLineEndPosition(line)
    pos = view.PositionRelative(start, column) if column > 0 else start
    return end if pos < 0 or pos > end or (pos == 0 and column > 0) else pos


def _select_payload(view: EditorView, payload: tuple[Any, ...]) -> None:
    """Select a location row's target (see ``LspFeatures._jump``)."""
    if payload[0] == "pos":
        _select(view, payload[2], payload[3])
        return
    pos = _char_offset(view, payload[2], payload[3])
    view.EnsureVisibleEnforcePolicy(view.LineFromPosition(pos))
    view.set_selections([(pos, pos)])
    view.VerticalCentreCaret()
