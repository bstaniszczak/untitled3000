"""What the ``history.*`` commands do. Store calls run on the ``AsyncRuntime`` and their
results come back through the Dispatcher (``run_async``); a store failure ends in the log
and one status message, never in an exception."""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

import wx

from untitled3000.core import history_ui
from untitled3000.core.async_bridge import run_async
from untitled3000.core.paths import normalize_path
from untitled3000.core.textfile import decode_bytes
from untitled3000.ui import diffview
from untitled3000.ui.palette import QuickItem

if TYPE_CHECKING:
    from untitled3000.services.local_history import DeletedFile, Entry
    from untitled3000.ui.editor.view import EditorView
    from untitled3000.ui.main_frame import MainFrame

log = logging.getLogger(__name__)

#: the version list's placeholder (the second action is the same row with Ctrl held)
PLACEHOLDER = "Enter: compare with the current text · Ctrl+Enter: restore this version"


def _failed(frame: MainFrame, what: str) -> Any:
    def failed(exc: BaseException) -> None:
        log.warning("local history: %s failed: %s", what, exc)
        if frame:
            frame.set_status_message(f"Local history: {what} failed ({exc})")

    return failed


def find_open_view(frame: MainFrame, path: Path) -> EditorView | None:
    """The open tab of ``path`` in any window (shown or parked)."""
    path = normalize_path(path)
    for w in list(getattr(frame.app, "windows", [frame])):
        if w:
            v = w.find_view(path)
            if v is None:
                v = next((x for x in w.all_views() if x.buffer.path == path), None)
            if v is not None:
                return v
    return None


def _ctrl_down() -> bool:
    return bool(wx.GetMouseState().ControlDown())


def _text_of(entry_bytes: bytes, entry: Entry, fallback: str) -> str:
    info = entry.encoding_info
    if info and info.get("encoding"):
        return history_ui.decode_version(entry_bytes, info)
    return decode_bytes(entry_bytes, fallback)[0].lstrip("\ufeff")


# -- the version list -------------------------------------------------------------------------
def show_file(frame: MainFrame, path: Path) -> None:
    """``history.show_file``: the versions of ``path``, newest first."""
    path = normalize_path(path)
    history = frame.app.history_recorder.history
    run_async(
        frame.app.runtime,
        frame.app.dispatcher,
        history.timeline(path),
        on_done=lambda entries: _show_versions(frame, path, entries),
        on_error=_failed(frame, "reading the versions"),
    )


def _show_versions(frame: MainFrame, path: Path, entries: list[Entry]) -> None:
    if not frame:
        return
    if not entries:
        frame.set_status_message(f"No local history for {path.name} yet (a save creates one)")
        return
    now = int(time.time() * 1000)
    view = find_open_view(frame, path)
    buffer_lines = view.GetLineCount() if view is not None else None
    items: list[QuickItem] = []
    for e in entries[: history_ui.MAX_PANEL_ROWS]:
        row = history_ui.version_row(
            time_ms=e.time_ms,
            now_ms=now,
            reason=e.reason,
            size=e.size,
            lines=e.lines,
            buffer_lines=buffer_lines,
        )
        items.append(QuickItem(row.text, row.hint, e, detail=row.detail))

    def picked(item: QuickItem) -> None:
        if not frame:
            return
        if _ctrl_down():
            restore_version(frame, path, item.payload)
        else:
            open_diff(frame, path, item.payload)

    frame.quick_panel().show(items, picked, placeholder=f"{path.name}: {PLACEHOLDER}")


# -- the diff -------------------------------------------------------------------------------------
def open_diff(frame: MainFrame, path: Path, entry: Entry) -> None:
    """The version ↔ the file's current text in a "DIFF: <file> (history hh:mm)" tab."""
    from untitled3000.ui.diffview.history import HistoryVersion

    path = normalize_path(path)
    app = frame.app
    source = HistoryVersion(app.history_recorder.history, path, entry)
    source.fallback = str(app.settings.get("files.fallback_encoding", "system") or "system")

    def provider() -> str | None:
        v = find_open_view(frame, path) if frame else None
        return v.get_text() if v is not None else None

    source.buffer_provider = provider
    source.sync_buffer()
    for tab in diffview.tabs(frame):  # the same version again: its tab, with the text now
        other = tab.controller.source
        if other.key == source.key and isinstance(other, HistoryVersion):
            other.sync_buffer()
    diffview.open_source(frame, source, None)


def active_history_source(frame: MainFrame) -> Any:
    """The ``HistoryVersion`` of the active diff tab (or of the active text tab that shows
    its diff without the diff view), else None."""
    tab = diffview.active_tab(frame)
    if tab is None:
        view = frame.active_view()
        return getattr(view, diffview.TEXT_SOURCE_ATTR, None) if view is not None else None
    src = tab.controller.source
    return src if getattr(src, "kind", "") == "history" else None


# -- restore --------------------------------------------------------------------------------------
def restore_version(frame: MainFrame, path: Path, entry: Entry) -> None:
    """Make the file's buffer the text of ``entry``: one undo step in the buffer, not a disk
    write (the tab becomes modified). The file is opened first when it is not."""
    path = normalize_path(path)
    app = frame.app
    history = app.history_recorder.history
    fallback = str(app.settings.get("files.fallback_encoding", "system") or "system")

    async def read() -> str | None:
        data = await history.read(entry.id)
        if data is None:
            return None
        return _text_of(data, entry, fallback)

    def done(text: str | None) -> None:
        if not frame:
            return
        if text is None:
            frame.set_status_message("Local history: that version is not available any more")
            return
        _put_text(frame, path, text, entry)

    run_async(
        app.runtime,
        app.dispatcher,
        read(),
        on_done=done,
        on_error=_failed(frame, "reading the version"),
    )


def _put_text(frame: MainFrame, path: Path, text: str, entry: Entry) -> None:
    when = history_ui.short_time(entry.time_ms)

    def put(view: EditorView) -> None:
        if view.buffer.preview_only is not None:
            frame.set_status_message(f"{path.name} is a preview: nothing to restore into")
            return
        new = history_ui.text_for_buffer(text, view.get_text())
        if view.replace_all_text(new):
            frame.set_status_message(
                f"Restored {path.name} from {when} (Undo reverts it; Save writes it)"
            )
        else:
            frame.set_status_message(f"{path.name} already has the text of {when}")
        frame.focus_view(view)

    frame.open_file(path, then=put, create_missing=True)


def restore_active_diff(frame: MainFrame) -> None:
    """``history.restore_version`` from a history diff tab."""
    src = active_history_source(frame)
    if src is None:
        frame.set_status_message(
            "Open a local history diff first (Local History: Show File History)"
        )
        return
    restore_version(frame, src.file, src.entry)


def restore_hunk(frame: MainFrame) -> None:
    """``history.restore_hunk``: the selected lines of the active history diff, else the hunk
    at its cursor, are put back into the file's buffer (the generic row operation
    ``restore`` of ``ui/diffview``: one undo step, nothing saved). In the text fallback
    (no diff view) the hunk the caret is in."""
    src = active_history_source(frame)
    if src is None:
        frame.set_status_message(
            "Open a local history diff first (Local History: Show File History)"
        )
        return
    tab = diffview.active_tab(frame)
    if tab is not None:
        tab.controller.apply_selection("restore")
    else:
        _restore_text_hunk(frame, src)


def _restore_text_hunk(frame: MainFrame, src: Any) -> None:
    """The text fallback: the hunk of the unified text the caret is in (``unified_text``
    gives it the document's own hunk index and header, which is checked: the text may be
    older than the buffer)."""
    from untitled3000.core.diffdoc import from_texts
    from untitled3000.core.hunk_restore import (
        change_rows_in,
        editor_lines,
        hunk_header_index,
        hunk_rows,
    )
    from untitled3000.ui.diffview.buffer_op import apply_buffer_edit

    view = frame.active_view()
    if view is None:
        return
    lines = editor_lines(view.get_text())  # numbered like GetCurrentLine(), unlike splitlines()
    caret = view.GetCurrentLine()
    index = hunk_header_index(lines, caret)
    if index is None:
        frame.set_status_message("Put the caret inside a hunk (below an @@ line) first")
        return
    header = next(x for x in reversed(lines[: caret + 1]) if x.startswith("@@ "))
    src.sync_buffer()
    app = frame.app
    fallback = str(app.settings.get("files.fallback_encoding", "system") or "system")

    async def plan() -> Any:
        loaded = await src.load(encoding=None, fallback=fallback)
        doc = from_texts(loaded.old_text, loaded.new_text)
        if index >= len(doc.hunks) or doc.hunks[index].header != header:
            raise ValueError("The file changed since this diff was made: open it again")
        rows = change_rows_in(doc, hunk_rows(doc, index))
        return await src.apply_rows("restore", doc, loaded, rows)

    def planned(edit: Any) -> None:
        if not frame:
            return
        apply_buffer_edit(
            frame,
            edit,
            lambda: frame.set_status_message(
                edit.message + " - open the diff again to see what is left"
            ),
            _failed(frame, "restoring the hunk"),
        )

    run_async(
        app.runtime, app.dispatcher, plan(), on_done=planned, on_error=_failed(frame, "restoring")
    )


# -- deleted files ---------------------------------------------------------------------------------
def show_deleted(frame: MainFrame) -> None:
    """``history.restore_deleted``: the project's files with history that are gone."""
    root = frame.project_root
    history = frame.app.history_recorder.history
    run_async(
        frame.app.runtime,
        frame.app.dispatcher,
        history.deleted_files(root),
        on_done=lambda found: _show_deleted(frame, root, found),
        on_error=_failed(frame, "looking for deleted files"),
    )


def _rel(path: str, root: Path | None) -> str:
    if root is not None:
        try:
            return Path(path).relative_to(root).as_posix()
        except ValueError:
            pass
    return path


def _show_deleted(frame: MainFrame, root: Path | None, found: list[DeletedFile]) -> None:
    if not frame:
        return
    if not found:
        frame.set_status_message("No deleted files with local history")
        return
    now = int(time.time() * 1000)
    items: list[QuickItem] = []
    for d in found:
        row = history_ui.deleted_row(
            rel_path=_rel(d.path, root),
            time_ms=d.last.time_ms,
            now_ms=now,
            size=d.last.size,
            lines=d.last.lines,
        )
        items.append(QuickItem(row.text, row.hint, d, detail=row.detail))

    def picked(item: QuickItem) -> None:
        if frame:
            restore_deleted(frame, item.payload)

    frame.quick_panel().show(items, picked, placeholder="Restore a deleted file…")


def restore_deleted(frame: MainFrame, deleted: DeletedFile) -> None:
    """Open the newest version of a deleted file as an unsaved tab bound to its path (Save
    writes it back); when its folder is gone too the text opens as an untitled tab."""
    import asyncio

    path = normalize_path(deleted.path)
    entry = deleted.last
    app = frame.app
    history = app.history_recorder.history
    fallback = str(app.settings.get("files.fallback_encoding", "system") or "system")

    async def read() -> tuple[str | None, bool, bool]:
        data = await history.read(entry.id)
        text = _text_of(data, entry, fallback) if data is not None else None
        parent_ok = await asyncio.to_thread(path.parent.is_dir)
        back = await asyncio.to_thread(path.exists)
        return text, parent_ok, back

    def done(result: tuple[str | None, bool, bool]) -> None:
        text, parent_ok, back = result
        if not frame:
            return
        if text is None:
            frame.set_status_message("Local history: that version is not available any more")
        elif back or parent_ok:  # exists again: restore into it; else a new file at the path
            _put_text(frame, path, text, entry)
        else:
            view = frame.new_file()
            view.replace_all_text(text)
            frame.set_status_message(
                f"The folder of {path.name} is gone: restored as an untitled tab "
                f"(was {path.parent})"
            )

    run_async(
        app.runtime,
        app.dispatcher,
        read(),
        on_done=done,
        on_error=_failed(frame, "reading the version"),
    )
