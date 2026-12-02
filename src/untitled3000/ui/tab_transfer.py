"""Moving a tab of any kind to another editor area (another window, or another place in its
own tab area).

* An **editor tab** moves as a new view of the same document (``ui/editor/move.py``
  ``move_view``): text, undo history, unsaved changes, carets, scroll and folds go along;
  its Markdown / plugin preview is re-created from its session state.
* A **diff tab** (``ui/diffview``) is re-created from its source in the target area: same
  layout and whitespace setting, its cursor line revealed (a web view cannot move to
  another window).
* The **documentation tab** is re-created on the same page, with its Back / Forward history.
* A **restored tab not built yet** (``ui/lazy_tabs.py``) is built first (its file read off
  the GUI thread), then moved.
* Other tabs (a Claude Code change proposal) stay where they are: :func:`movable` is False.

Within one tab area nothing is re-created: the page itself moves (``EditorTabs.move_page``
/ ``split_page``).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

import wx

from untitled3000.ui.editor.page import EditorPage
from untitled3000.ui.lazy_tabs import TabPlaceholder

if TYPE_CHECKING:
    from untitled3000.core.tab_layout import Side
    from untitled3000.ui.main_frame import MainFrame
    from untitled3000.ui.tabs import EditorTabs

log = logging.getLogger(__name__)


def _kind(page: object) -> str:
    return type(page).__name__


def movable(page: wx.Window | None) -> bool:
    """A tab that can move to another window."""
    if page is None or not page:
        return False
    return isinstance(page, EditorPage | TabPlaceholder) or _kind(page) in ("DiffTab", "DocsPage")


def when_real(frame: MainFrame, page: wx.Window, fn: Callable[[wx.Window], Any]) -> None:
    """``fn(page)`` now; for a restored tab whose editor is not built yet, ``fn`` gets the
    real page once it is there (nothing happens when building it fails: the file is gone)."""
    if isinstance(page, TabPlaceholder):

        def built(view: Any) -> None:
            real = view.page
            if real is not None and real:
                fn(real)

        frame.lazy.realize(page, built)
    else:
        fn(page)


def move(
    frame: MainFrame,
    page: wx.Window,
    target: EditorTabs,
    *,
    group: int | None = None,
    index: int | None = None,
    side: Side | None = None,
    select: bool = True,
) -> bool:
    """Move ``page`` (a tab of any of ``frame``'s areas) into ``target``: group ``group``
    (default: the active one) at ``index`` (default: the end), or a new group on ``side``
    of ``group``. A restored tab is built first, so the move may finish later. False: this
    kind of tab cannot move."""
    if not movable(page):
        return False
    when_real(
        frame,
        page,
        lambda real: transfer(
            frame, real, target, group=group, index=index, side=side, select=select
        ),
    )
    return True


def transfer(
    frame: MainFrame,
    page: wx.Window,
    target: EditorTabs,
    *,
    group: int | None = None,
    index: int | None = None,
    side: Side | None = None,
    select: bool = True,
) -> wx.Window | None:
    """:func:`move` for a page that is built (no placeholder): done when it returns. The
    page showing the tab in ``target`` now (None: not movable, or no longer a tab - e.g. a
    restored tab moved twice before it was built: the second move finds the first one's
    retired page)."""
    if not target or not page:
        return None
    if target.GetPageIndex(page) >= 0:  # its own tab area: the page itself moves
        if side is not None:
            target.split_page(page, side, group)
        elif group is not None and group in target.group_ids():
            target.move_page(page, group, len(target.group_pages(page)) if index is None else index)
        if select:
            target.select_page(page, focus=True)
        return page
    if frame.areas.of_page(page) is None or not movable(page):
        return None
    gid = group if group is not None and group in target.group_ids() else None
    if side is not None:
        gid = target.add_group(side, beside=gid)
    new: wx.Window | None = None
    try:
        if isinstance(page, EditorPage):
            new = _move_editor(frame, page, target, gid, index, select)
        elif _kind(page) == "DiffTab":
            new = _move_diff(frame, page, target, gid, index, select)
        elif _kind(page) == "DocsPage":
            new = _move_docs(frame, page, target, gid, index, select)
    finally:
        if side is not None and new is None and target:
            target.prune_empty_groups()  # the new group stayed empty
    return new


def to_new_window(
    frame: MainFrame, page: wx.Window, rect: tuple[int, int, int, int] | None = None
) -> None:
    """``page`` into a new floating window (``rect``: where; default cascaded from the
    tab's window). A restored tab is built first. When the move fails, the new window goes
    again (anything that reached it back to the main window) and an error is shown."""

    def go(real: wx.Window) -> None:
        if frame.areas.of_page(real) is None or not frame.can_create_floating_window():
            return  # moved or closed meanwhile
        win = frame.create_floating_window(rect=rect)
        try:
            new = transfer(frame, real, win.notebook)
        except Exception:
            log.exception("cannot move a tab to a new window")
            new = None
        if new is None:
            frame.close_floating_window(win)
            frame.show_error("The tab could not be moved to a new window")

    when_real(frame, page, go)


def _place(target: EditorTabs, page: wx.Window, index: int | None) -> None:
    if index is None:
        return
    gid = target.group_of(page)
    if gid is not None:
        target.move_page(page, gid, index)


def _remove(frame: MainFrame, page: wx.Window) -> None:
    """The old page of a re-created tab: out of its area, destroyed."""
    area = frame.areas.of_page(page)
    if area is not None:
        area.notebook.DeletePage(area.notebook.GetPageIndex(page))


def _move_editor(
    frame: MainFrame,
    page: EditorPage,
    target: EditorTabs,
    gid: int | None,
    index: int | None,
    select: bool,
) -> wx.Window | None:
    from untitled3000.ui.editor.move import move_view

    new = move_view(page.view, target, group=gid, index=index, select=select)
    if new.is_preview:  # moved on purpose: no longer the transient Goto Anything tab
        frame.keep_preview(new)
    if select:
        frame.focus_view(new)
    return new.page


def _move_diff(
    frame: MainFrame,
    old: Any,
    target: EditorTabs,
    gid: int | None,
    index: int | None,
    select: bool,
) -> wx.Window | None:
    from untitled3000.ui.diffview.tab import DiffTab

    c = old.controller
    tab = DiffTab(target, frame, c.source, old.state)
    tab.controller.layout = c.layout
    tab.controller.ignore_whitespace = c.ignore_whitespace
    target.AddPage(tab, tab.controller.title(), select=select, group=gid)
    _place(target, tab, index)
    tab.title_changed()
    reveal = cursor_line(c)
    if reveal is not None:
        tab.controller.reveal(*reveal)
    tab.start()
    _remove(frame, old)
    if select:
        tab.focus_page()
    return tab


def cursor_line(controller: Any) -> tuple[str, int] | None:
    """The (side, line) of a diff page's cursor row, to reveal it in the re-created tab."""
    doc, row = controller.doc, controller.cursor
    if doc is None or row is None or not 0 <= row < len(doc.rows):
        return None
    r = doc.rows[row]
    if r.new is not None:
        return ("new", r.new)
    if r.old is not None:
        return ("old", r.old)
    return None


def _move_docs(
    frame: MainFrame,
    old: Any,
    target: EditorTabs,
    gid: int | None,
    index: int | None,
    select: bool,
) -> wx.Window | None:
    from untitled3000.ui.docs_viewer import DocsPage

    page = DocsPage(target, frame)
    target.AddPage(page, "Documentation", select=select, group=gid)
    _place(target, page, index)
    page.adopt_history(old)
    _remove(frame, old)
    return page
