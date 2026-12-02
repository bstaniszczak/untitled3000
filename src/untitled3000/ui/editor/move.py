"""Moving an editor tab to another tab area as a **new view of the same document**.

A tab never reparents its editor widget (a web view preview would not survive it, and the
floating windows of 0.7.0 are other top-level frames). :func:`move_view` builds a new
:class:`~untitled3000.ui.editor.page.EditorPage` in the target ``EditorTabs`` whose view
shares the old view's Scintilla document and its per-buffer state (the document owner,
``core/document.py``), copies what Scintilla keeps per view (selections, scroll, closed
folds, zoom) and what we keep per view (overrides, the preview flag), hands the language
server / git / debugger / review / plugin state over to the new view (each subsystem's
``view_moved(old, new)``), and retires the old view. See ``docs/dev/document-owner.md``.

Never a subsystem's ``detach`` on the old view: it would clear document data (gutter marks,
diagnostics) and close the document on its language servers.

A lazy tab placeholder (``ui/lazy_tabs.py``) has no view: the caller builds its editor
first, then moves it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import wx.stc as stc

from untitled3000.core.selection import SelectionState
from untitled3000.ui.deferred import post_alive
from untitled3000.ui.editor.page import EditorPage
from untitled3000.ui.tabs import EditorTabs

if TYPE_CHECKING:
    from untitled3000.ui.editor.view import EditorView
    from untitled3000.ui.main_frame import MainFrame

#: the view's callbacks the frame wires (``MainFrame.wire_view``) and the language server
#: sets (``on_text_changed``): cleared on the old view so nothing reaches the old window
_CALLBACKS = (
    "on_dirty_changed",
    "on_caret_moved",
    "on_scrolled",
    "on_configured",
    "on_files_dropped",
    "on_context_menu",
    "on_text_changed",
    "on_char_typed",
    "on_text_input",
)


@dataclass
class ViewSnapshot:
    """What a view keeps of its own (Scintilla per-view state + ours)."""

    selections: list[tuple[int, int]]  # (anchor, caret) in Scintilla's order
    main: int
    first_visible_line: int  # a document line
    x_offset: int
    folded_lines: list[int]  # header lines of the closed folds
    zoom: int
    font_delta: int
    overrides: dict[str, object] = field(default_factory=dict)
    is_preview: bool = False
    extra_marks: bool = False
    sel_state: SelectionState | None = None  # Ctrl+D / Ctrl+U history of the selections


def capture(view: EditorView) -> ViewSnapshot:
    from untitled3000.ui.workspace import folded_lines

    n = view.GetSelections()
    return ViewSnapshot(
        selections=[(view.GetSelectionNAnchor(i), view.GetSelectionNCaret(i)) for i in range(n)],
        main=view.GetMainSelection(),
        first_visible_line=view.DocLineFromVisible(view.GetFirstVisibleLine()),
        x_offset=view.GetXOffset(),
        folded_lines=folded_lines(view),
        zoom=view.GetZoom(),
        font_delta=view._font_delta,  # pyright: ignore[reportPrivateUsage]
        overrides=dict(view.overrides),
        is_preview=view.is_preview,
        extra_marks=view.extra_marks,
        sel_state=view._sel_state,  # pyright: ignore[reportPrivateUsage]
    )


def prepare(view: EditorView, snap: ViewSnapshot) -> None:
    """What must be in place before the new view is configured (it shapes the styles)."""
    view.overrides = dict(snap.overrides)
    view._font_delta = snap.font_delta  # pyright: ignore[reportPrivateUsage]
    view.is_preview = snap.is_preview
    view.extra_marks = snap.extra_marks


def restore(view: EditorView, snap: ViewSnapshot) -> None:
    """Folds, selections and scroll of ``snap`` on a configured view of the same document
    (fold levels are document data: no lexing needed)."""
    count = view.GetLineCount()
    for line in sorted(snap.folded_lines, reverse=True):
        if (
            line < count
            and view.GetFoldExpanded(line)
            and view.GetFoldLevel(line) & stc.STC_FOLDLEVELHEADERFLAG
        ):
            view.ToggleFold(line)
    if snap.zoom != view.GetZoom():
        view.SetZoom(snap.zoom)
    n = view.GetLength()
    sels = [(min(a, n), min(c, n)) for a, c in snap.selections] or [(0, 0)]
    view.set_selections(sels, snap.main)
    view._sel_state = snap.sel_state  # pyright: ignore[reportPrivateUsage]
    view.SetFirstVisibleLine(view.VisibleFromDocLine(min(snap.first_visible_line, count - 1)))
    view.SetXOffset(snap.x_offset)


def retire(view: EditorView) -> None:
    """The old view of a moved tab: no callbacks, and an empty document of its own, so it no
    longer receives the shared document's notifications until it is destroyed."""
    for name in _CALLBACKS:
        setattr(view, name, None)
    if view:
        doc = view.CreateDocument()
        view.SetDocPointer(doc)  # adds a reference; the shared document loses one
        view.ReleaseDocument(doc)  # now owned by the view alone


def frame_of(area: EditorTabs) -> MainFrame | None:
    """The window whose editor area ``area`` is (the main window, also for the tabs of its
    floating windows: ``ui/editor_area.py``), or None."""
    from untitled3000.ui.editor_area import area_of

    owner = area_of(area)
    return owner.frame if owner is not None else None


def move_view(
    view: EditorView,
    target: EditorTabs,
    *,
    src_frame: MainFrame | None = None,
    dst_frame: MainFrame | None = None,
    group: int | None = None,
    index: int | None = None,
    select: bool = True,
) -> EditorView:
    """Show ``view``'s tab in ``target`` (group ``group``, at ``index``; default: the end of
    its active group) as a new view of the same document; the old view's page leaves its
    tab area now and is destroyed one dispatcher turn later (the move may start inside one
    of its event handlers). Returns the new view.

    ``src_frame``: the window the tab leaves (default: its page's frame) - its language
    server / git / debugger / review bridges hand the document over and its panes (minimap,
    outline, find) let go of the old view. ``dst_frame``: the window of ``target`` (default:
    its top-level frame) - it builds and wires the new view. The same window: both equal."""
    from untitled3000.ui.minimap import VIEWPORT_MARKER

    old = view
    old_page = old.page
    if not isinstance(old_page, EditorPage) or old_page.view is not old:
        raise ValueError("not the editor of a tab")
    src = src_frame if src_frame is not None else old_page.frame
    dst = dst_frame if dst_frame is not None else frame_of(target) or src
    if src is None or dst is None:
        raise ValueError("the tab's window is not known")
    same = src is dst
    owner = old.owner
    snap = capture(old)
    if not same:
        snap.is_preview = False  # Goto Anything's preview tab is a tab of its own window
    preview_state = old_page.previews.session_state()
    app = dst.app

    page = EditorPage(target, owner.buffer, frame=dst, owner=owner)
    new = page.view
    owner.detach(old)  # the new view records from now on; live_view() finds it
    prepare(new, snap)
    page.configure(app.settings, app.theme)
    restore(new, snap)

    # hand-overs on the window the tab leaves, while the old view still shows the document
    src.lsp.view_moved(old, new)
    src.git.view_moved(old, new)
    src.debug.view_moved(old, new)
    src.forge.view_moved(old, new)
    plugins = getattr(app, "plugins", None)
    if plugins is not None:
        plugins.ui.view_moved(old, new)
    src.find_panel.view_moved(old, new, same_window=same)
    if src._preview_view is old:  # pyright: ignore[reportPrivateUsage]
        src._preview_view = new if same else None  # pyright: ignore[reportPrivateUsage]
    if src.minimap.editor is old and old:
        old.MarkerDeleteAll(VIEWPORT_MARKER)  # in the shared document, while it still is
        src.minimap.attach(None, app.theme)
    outline_followed = src.outline.view is old
    old_page.previews.dispose()  # its web view goes; the new page builds its own
    dst.wire_view(new)
    retire(old)

    source = old_page.GetParent()
    target.AddPage(page, owner.buffer.display_name, select=select, group=group)
    if index is not None:
        found = target.group_of(page)
        if found is not None:
            target.move_page(page, found, index)
    if owner.buffer.conflict:
        dst.docs.show_conflict_bar(new)
    if preview_state is not None:
        page.previews.restore(preview_state)
    if isinstance(source, EditorTabs):
        at = source.GetPageIndex(old_page)
        if at >= 0:
            source.RemovePage(at)
    old_page.Hide()
    post_alive(app.dispatcher, old_page, old_page.Destroy)
    dst._update_tab(new)  # pyright: ignore[reportPrivateUsage]
    for frame in (src,) if same else (src, dst):
        frame._sync_minimap()  # pyright: ignore[reportPrivateUsage]
    if outline_followed:
        src.outline.attach(None)  # never the retired view's (empty) text
        src._sync_outline()  # pyright: ignore[reportPrivateUsage]
    if select:
        new.SetFocus()
    return new
