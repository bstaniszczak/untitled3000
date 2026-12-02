"""Undo of the last multi-file edit (``edit.undo_multi_file_edit``): the GUI side of
``core/multi_edit_undo.py``.

After an Edit Preview of two or more files was applied, :func:`remember` keeps an
:class:`AppliedEdit` (the pure record + the tabs it changed + the bytes written on disk) on
``frame.edit_preview.applied`` — only the **last** one — and shows the status-bar notice
"Changed N files — click to Undo". :func:`undo_last` reverts it, all or nothing:

1. the state *now* is read — tabs on the GUI thread, files on disk in the executor — and
   ``check_undo`` decides: anything touched changed since → nothing is undone and the
   status bar lists the files;
2. files written on disk get their old bytes back (``write_disk_edits``: checks each file
   is still as written, restores the ones already reverted when one fails);
3. then the tabs: each open tab's one undo step (only while its change counter still
   matches). A tab that changed during the disk writes puts the files back.

A closed file that was **opened in a tab since** is compared by the tab's text (as the
file would be written). If it still holds the edit, the tab's text is put back to the old
text as one undo step of that tab and the disk is left alone: the tab is then *modified*
(its text differs from the file) and the normal dirty / save flow decides — Ctrl+S writes
the old text back, Ctrl+Z redoes the edit — rather than the undo writing a file under a
tab behind its back.

The record is dropped on a project switch and when the window closes.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import time
import weakref
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from untitled3000.core.async_bridge import run_async
from untitled3000.core.multi_edit_undo import (
    FileRecord,
    FileState,
    MultiEditRecord,
    check_undo,
    disk_file,
    tab_file,
)
from untitled3000.core.textfile import content_hash, decode_bytes, encode_text
from untitled3000.core.workspace_edit import (
    DiskEdit,
    EditRefused,
    RestoreReport,
    restore_disk_edits,
    write_disk_edits,
)
from untitled3000.ui.deferred import post_alive

if TYPE_CHECKING:
    from untitled3000.ui.editor.view import EditorView
    from untitled3000.ui.main_frame import MainFrame

log = logging.getLogger(__name__)

MAX_LISTED = 5
#: a run that never ended (a cancelled future runs no callback) stops blocking after this
BUSY_TIMEOUT_S = 120.0


@dataclass(eq=False)
class AppliedEdit:
    """The last applied multi-file edit: the record, the tabs it changed (by ``path_key``)
    and the bytes written to each disk file (the record keeps only their hash)."""

    record: MultiEditRecord
    views: dict[str, weakref.ref[EditorView]] = field(default_factory=dict)  # weak: no tab kept
    after: dict[str, bytes] = field(default_factory=dict)
    files: int = 0
    project: Path | None = None  # the window's project when the edit ran
    busy_since: float | None = None  # when the running undo began (None: none runs)

    @property
    def busy(self) -> bool:
        """An undo is running: a second call is ignored. Self-healing: a run that never
        called :meth:`idle` (its future was cancelled) counts only for
        :data:`BUSY_TIMEOUT_S`."""
        s = self.busy_since
        return s is not None and time.monotonic() - s < BUSY_TIMEOUT_S

    def begin(self) -> None:
        self.busy_since = time.monotonic()

    def idle(self) -> None:
        self.busy_since = None

    def view(self, key: str) -> EditorView | None:
        """The tab the edit changed (None: closed / destroyed since)."""
        ref = self.views.get(key)
        v = ref() if ref is not None else None
        return v if v else None


def remember(
    frame: MainFrame,
    title: str,
    files: int,
    tabs: list[tuple[str, Path, EditorView]],
    disk: list[DiskEdit],
    project: Path | None = None,
) -> None:
    """Keep the edit just applied (``files`` files; fewer than two: nothing to undo as one)
    and offer Undo in the status bar. ``project``: the window's project when the edit was
    started; if the window has left it meanwhile nothing is kept."""
    from untitled3000.core.paths import path_key

    pane = frame.edit_preview
    pane.applied = None
    records: list[FileRecord] = [tab_file(k, p, v.buffer.id, v.change_counter) for k, p, v in tabs]
    after: dict[str, bytes] = {}
    for e in disk:
        key = path_key(e.path)
        records.append(disk_file(key, e.path, e.original, e.new_data))
        after[key] = e.new_data
    if files < 2 or not records or frame.project_root != project:
        return
    pane.applied = AppliedEdit(
        MultiEditRecord(title, tuple(records)),
        {k: weakref.ref(v) for k, _p, v in tabs},
        after,
        files,
        project,
    )

    def notice() -> None:  # after the caller's own "Renamed …" message
        if pane.applied is not None:
            frame.set_status_action(
                f"Changed {files} files — click to Undo",
                lambda: frame.run_command("edit.undo_multi_file_edit"),
                timeout=60.0,
            )

    post_alive(frame.app.dispatcher, frame, notice)


def _tab_text_hash(view: EditorView) -> bytes | None:
    """``content_hash`` of the tab's text as the file would be written."""
    try:
        return content_hash(encode_text(view.GetText(), view.buffer.fmt))
    except UnicodeError, LookupError:
        return None


def _names(paths: list[Path]) -> str:
    shown = ", ".join(p.name for p in paths[:MAX_LISTED])
    more = len(paths) - MAX_LISTED
    return shown + (f" and {more} more" if more > 0 else "")


def undo_last(frame: MainFrame) -> None:
    """Revert the last multi-file edit if nothing it touched changed since (see the module
    docstring); otherwise say which files changed and change nothing. A second call while
    one is running is ignored."""

    pane = frame.edit_preview
    applied = pane.applied
    if applied is None:
        frame.set_status_message("No multi-file edit to undo")
        return
    if applied.busy:
        return
    if frame.project_root != applied.project:  # the project was left: not this edit's files
        pane.applied = None
        frame.set_status_message("No multi-file edit to undo")
        return
    applied.begin()
    try:
        _start_undo(frame, applied)
    except BaseException:  # the setup failed before any callback could clear the flag
        applied.idle()
        raise


def _start_undo(frame: MainFrame, applied: AppliedEdit) -> None:
    from untitled3000.ui.lsp.edits import open_views

    pane = frame.edit_preview
    app = frame.app
    record = applied.record
    views = open_views(frame)
    tabs: dict[str, FileState] = {}
    for f in record.files:
        if f.kind == "tab":
            v = applied.view(f.key)
            tabs[f.key] = FileState(tab=(v.buffer.id, v.change_counter) if v else None)
        else:
            v = views.get(f.key)
            if v:
                tabs[f.key] = FileState(
                    tab=(v.buffer.id, v.change_counter), tab_hash=_tab_text_hash(v)
                )
    on_disk = [f for f in record.files if f.kind == "disk" and f.key not in tabs]

    idle = applied.idle  # every way out of the undo ends here

    def guarded[**P](fn: Callable[P, None]) -> Callable[P, None]:
        """A posted callback that raises must not leave the undo marked as running (the
        dispatcher only logs): the user gets a message and the next Undo can run."""

        @functools.wraps(fn)
        def run(*a: P.args, **kw: P.kwargs) -> None:
            try:
                fn(*a, **kw)
            except Exception as exc:
                failed(exc)

        return run

    async def read() -> dict[str, tuple[bytes, int, int] | None]:
        def work() -> dict[str, tuple[bytes, int, int] | None]:
            out: dict[str, tuple[bytes, int, int] | None] = {}
            for f in on_disk:
                try:
                    st = f.path.stat()  # before the read: the data is at least as new
                    out[f.key] = (content_hash(f.path.read_bytes()), st.st_mtime_ns, st.st_size)
                except OSError:
                    out[f.key] = None
            return out

        return await asyncio.get_running_loop().run_in_executor(None, work)

    def failed(exc: BaseException) -> None:
        idle()
        log.error("undo of the multi-file edit failed", exc_info=exc)
        if frame:
            frame.show_error(f"Undo failed: {exc}")

    def read_done(reads: dict[str, tuple[bytes, int, int] | None]) -> None:
        if not frame or pane.applied is not applied or frame.project_root != applied.project:
            idle()
            return
        current = dict(tabs)
        for f in on_disk:
            got = reads.get(f.key)
            current[f.key] = FileState(disk_hash=got[0] if got else None)
        res = check_undo(record, current)
        if not res.ok:
            idle()
            frame.set_status_message(
                f"Not undone \u2014 changed since the edit: {_names(list(res.changed))}",
                timeout=12.0,
            )
            return
        edits = []
        for f in on_disk:
            got = reads[f.key]
            assert got is not None and f.before is not None  # check_undo proved the file
            edits.append(
                DiskEdit(
                    f.path,
                    applied.after[f.key],
                    f.before,
                    got[1],
                    got[2],
                    expected_hash=f.after_hash,
                )
            )
        write(edits, tabs)

    def write(edits: list[DiskEdit], states: dict[str, FileState]) -> None:
        async def go() -> None:
            await asyncio.get_running_loop().run_in_executor(
                None, functools.partial(write_disk_edits, edits)
            )

        def done(_: None) -> None:
            if not frame or pane.applied is not applied:
                _put_back(edits)
                return
            problem = _tabs_changed(frame, applied, states)
            if problem is not None:
                _put_back(edits, problem)
                return
            _revert_tabs(frame, applied)
            pane.applied = None
            idle()
            frame.set_status_message(f"Undid the edit of {applied.files} files")

        def refused(exc: BaseException) -> None:
            if isinstance(exc, EditRefused):  # write_disk_edits already restored the rest
                idle()
                if frame:
                    frame.set_status_message(f"Not undone \u2014 {exc}", timeout=12.0)
            else:
                failed(exc)

        run_async(app.runtime, app.dispatcher, go(), on_done=guarded(done), on_error=refused)

    def _put_back(edits: list[DiskEdit], why: str = "the window changed") -> None:
        """A tab changed while the files were written back: write the edit's bytes again —
        only into files that still hold what was just written."""

        async def go() -> RestoreReport:
            return await asyncio.get_running_loop().run_in_executor(
                None, functools.partial(restore_disk_edits, edits)
            )

        def restored(report: RestoreReport) -> None:
            idle()
            extra = f"; {report.describe()}" if report else ""
            if frame:
                frame.set_status_message(f"Not undone \u2014 {why}{extra}", timeout=12.0)

        run_async(app.runtime, app.dispatcher, go(), on_done=guarded(restored), on_error=failed)

    run_async(app.runtime, app.dispatcher, read(), on_done=guarded(read_done), on_error=failed)


def _tabs_changed(
    frame: MainFrame, applied: AppliedEdit, states: dict[str, FileState]
) -> str | None:
    """Right before the tabs are reverted: did one change while the disk was written?"""
    from untitled3000.ui.lsp.edits import open_views

    views = open_views(frame)
    for f in applied.record.files:
        if f.kind == "tab":
            v = applied.view(f.key)
            if v is None or (v.buffer.id, v.change_counter) != (f.buffer_id, f.counter):
                return f"{f.path.name} changed meanwhile"
            continue
        v = views.get(f.key)
        was = states.get(f.key)
        if v is None and was is not None:  # a tab it was compared by is gone now
            return f"{f.path.name} changed meanwhile"
        if v and (was is None or _tab_text_hash(v) != f.after_hash):  # opened / typed in
            return f"{f.path.name} changed meanwhile"
    return None


def _revert_tabs(frame: MainFrame, applied: AppliedEdit) -> None:
    """Each tab the edit changed: its one undo step; a file opened since: its old text as one
    undo step (see the module docstring)."""
    from untitled3000.ui.lsp.edits import apply_replacements, open_views

    fallback = str(frame.app.settings.get("files.fallback_encoding", "system"))
    views = open_views(frame)
    for f in applied.record.files:
        if f.kind == "tab":
            v = applied.view(f.key)
            if v and v.CanUndo():
                v.Undo()
        else:
            v = views.get(f.key)
            if v and f.before is not None:  # opened since, still holding the edit
                text = decode_bytes(f.before, fallback)[0]
                apply_replacements(v, [(0, v.GetLength(), text)])
