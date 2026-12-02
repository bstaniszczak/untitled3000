"""Applying a ``WorkspaceEdit`` (rename, code action, server ``workspace/applyEdit``): the
GUI side of ``core/workspace_edit.py``. Open tabs get one undo step each, closed files
inside the project are edited on disk off the GUI thread. ``LspFeatures`` delegates here.
"""

from __future__ import annotations

import functools
import logging
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from untitled3000.core.paths import path_key
from untitled3000.core.text_edits import plan_workspace_edit, to_replacements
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

if TYPE_CHECKING:
    from untitled3000.ui.editor.view import EditorView
    from untitled3000.ui.main_frame import MainFrame

log = logging.getLogger(__name__)

Replacement = tuple[int, int, str]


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


class WorkspaceEdits:
    """Applies workspace edits for one window (``frame``); ``rel`` shortens a path for
    messages."""

    def __init__(self, frame: MainFrame, rel: Callable[[Path], str]) -> None:
        self.frame = frame
        self._rel = rel

    def open_views(self) -> dict[str, EditorView]:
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

    def apply(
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
        views = self.open_views()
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
