"""The host side of a row operation: put a :class:`~.sources.BufferEdit` into the editor
buffer (``docs/dev/diffview.md``, "Row operations").

Runs on the GUI thread — the buffer is a widget, so it cannot happen in the source's
coroutine. The file is opened first when it is not open (the same ``open_file`` the whole-
version restore uses; the tab is not focused: the user stays in the diff), then, still in
the ``then`` callback, the buffer is checked against the edit's ``base`` and replaced with
``replace_all_text`` — one undo step, nothing written to disk (the tab becomes modified).
Exactly one of ``on_done`` / ``on_error`` runs. The module imports no wx.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import TYPE_CHECKING

from untitled3000.core import history_ui

if TYPE_CHECKING:
    from untitled3000.ui.diffview.sources import BufferEdit
    from untitled3000.ui.editor.view import EditorView
    from untitled3000.ui.main_frame import MainFrame

#: seconds the file may take to open. ``open_file`` has no failure callback: a failed open
#: (not found, binary, too large, unreadable) shows its own error and never calls ``then``,
#: so the timeout is the only signal; its message says "could not open" (the real reason is
#: in the editor's own message)
OPEN_TIMEOUT = 15.0
CHANGED = "The file changed since the diff was built - the diff is reloaded, try again"

_EOL = re.compile(r"\r\n|\r")


def same_text(a: str, b: str) -> bool:
    """Equal apart from the kind of line ending (a file opened just now may differ in it)."""
    return a == b or _EOL.sub("\n", a) == _EOL.sub("\n", b)


def apply_buffer_edit(
    frame: MainFrame,
    edit: BufferEdit,
    on_done: Callable[[], None],
    on_error: Callable[[BaseException], None],
) -> None:
    """See the module docstring."""
    settled = False
    timer = None

    def finish(error: BaseException | None) -> None:
        nonlocal settled
        if settled:
            return
        settled = True
        if timer is not None:
            timer.cancel()
        if error is None:
            on_done()
        else:
            on_error(error)

    def put(view: EditorView) -> None:
        if settled:
            return
        if view.buffer.preview_only is not None:
            finish(ValueError(f"{edit.path.name} is a preview: nothing to restore into"))
            return
        if view.GetReadOnly():  # Scintilla would ignore the edit silently
            finish(ValueError(f"{edit.path.name} is read-only in the editor: nothing changed"))
            return
        current = view.get_text()
        if edit.base is not None and not same_text(current, edit.base):
            finish(ValueError(CHANGED))
            return
        assert edit.text is not None
        view.replace_all_text(history_ui.text_for_buffer(edit.text, current))
        finish(None)

    if edit.text is None:  # state-only: no buffer change, nothing to open or check
        return finish(None)
    if not frame:
        return finish(RuntimeError("The window is closed"))
    timer = frame.app.dispatcher.call_later(
        OPEN_TIMEOUT, lambda: finish(TimeoutError(f"Could not open {edit.path.name}"))
    )
    frame.open_file(edit.path, then=put, create_missing=True, focus=False, select=False)
