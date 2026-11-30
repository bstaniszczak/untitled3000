"""View/window commands: tabs, toggles, font size, fullscreen."""

from __future__ import annotations

from typing import Any

from untitled3000.core.commands import CommandContext, CommandSet

commands = CommandSet(owner="builtin")


def _tabs(ctx: CommandContext) -> int:
    return ctx.window.notebook.GetPageCount()


FOCUS_DIRECTIONS = ("left", "right", "top", "bottom", "next", "previous", "last")


def _focus_active(ctx: CommandContext) -> None:
    view = ctx.window.active_view()  # None: documentation tab, restored tab still loading
    if view is not None:
        view.SetFocus()


@commands.command("view.next_tab", title="View: Next Tab", is_enabled=lambda c: _tabs(c) > 1)
def next_tab(ctx: CommandContext) -> None:
    """Switch to the next tab."""
    nb = ctx.window.notebook
    nb.SetSelection((nb.GetSelection() + 1) % nb.GetPageCount())
    _focus_active(ctx)


@commands.command("view.prev_tab", title="View: Previous Tab", is_enabled=lambda c: _tabs(c) > 1)
def prev_tab(ctx: CommandContext) -> None:
    """Switch to the previous tab."""
    nb = ctx.window.notebook
    nb.SetSelection((nb.GetSelection() - 1) % nb.GetPageCount())
    _focus_active(ctx)


@commands.command(
    "editor.focus",
    title="View: Focus Editor",
    is_enabled=lambda c: c.window.active_view() is not None,
)
def focus_editor(ctx: CommandContext) -> None:
    """Move keyboard focus to the active editor."""
    ctx.window.active_view().SetFocus()


@commands.command("view.select_tab")
def select_tab(ctx: CommandContext, index: int) -> None:
    """Select tab by index (negative counts from the end)."""
    nb = ctx.window.notebook
    n = nb.GetPageCount()
    if not n:
        return
    i = index if index >= 0 else n + index
    if 0 <= i < n:
        nb.SetSelection(i)
        _focus_active(ctx)


def _is_on(key: str):
    return lambda ctx: ctx.view is not None and bool(ctx.view.setting(key, False))


def _toggle(ctx: CommandContext, key: str) -> None:
    """Toggle a boolean setting for the active view only (a view-local override)."""
    ctx.view.set_override(key, not bool(ctx.view.setting(key, False)))


@commands.command(
    "view.toggle_line_numbers",
    title="View: Toggle Line Numbers",
    kind="text",
    is_checked=_is_on("editor.line_numbers"),
)
def toggle_line_numbers(ctx: CommandContext) -> None:
    """Show/hide line numbers in this tab."""
    _toggle(ctx, "editor.line_numbers")


@commands.command(
    "view.toggle_whitespace",
    title="View: Toggle Whitespace",
    kind="text",
    is_checked=_is_on("editor.show_whitespace"),
)
def toggle_whitespace(ctx: CommandContext) -> None:
    """Show/hide whitespace characters in this tab."""
    _toggle(ctx, "editor.show_whitespace")


@commands.command(
    "view.toggle_word_wrap",
    title="View: Toggle Word Wrap",
    kind="text",
    is_checked=_is_on("editor.word_wrap"),
)
def toggle_word_wrap(ctx: CommandContext) -> None:
    """Toggle word wrap in this tab."""
    _toggle(ctx, "editor.word_wrap")


@commands.command(
    "view.toggle_indent_guides",
    title="View: Toggle Indent Guides",
    kind="text",
    is_checked=_is_on("editor.indent_guides"),
)
def toggle_indent_guides(ctx: CommandContext) -> None:
    """Show/hide indentation guides in this tab."""
    _toggle(ctx, "editor.indent_guides")


@commands.command(
    "view.toggle_minimap",
    title="View: Toggle Minimap Pane",
    is_checked=lambda c: c.window.panes.is_shown("minimap"),
)
def toggle_minimap(ctx: CommandContext) -> None:
    """Show/hide the Minimap pane (follows the active tab; dockable/floating)."""
    ctx.window.panes.toggle("minimap")
    ctx.window.after_layout_change()


@commands.command(
    "view.toggle_outline",
    title="View: Toggle Outline Pane",
    is_checked=lambda c: c.window.panes.is_shown("outline"),
)
def toggle_outline(ctx: CommandContext) -> None:
    """Show/hide the Outline pane: symbols of the active tab (classes, functions, …) from
    the language server, or Python's own parser without one. Click / Enter goes to a
    symbol; the box at the top filters. Dockable/floating like every pane."""
    ctx.window.panes.toggle("outline")
    ctx.window.after_layout_change()


@commands.command("view.focus_outline", title="View: Focus Outline Filter")
def focus_outline(ctx: CommandContext) -> None:
    """Show the Outline pane and put the cursor in its filter box."""
    ctx.window.panes.show("outline", True)
    ctx.window.after_layout_change()
    ctx.window.outline.focus_filter()


@commands.command(
    "view.toggle_problems",
    title="View: Toggle Problems Pane",
    is_checked=lambda c: c.window.panes.is_shown("problems"),
)
def toggle_problems(ctx: CommandContext) -> None:
    """Show/hide the Problems pane: errors and warnings from the language servers for the
    whole project. Enter / double-click opens a problem; the buttons filter by severity."""
    ctx.window.panes.toggle("problems")
    ctx.window.after_layout_change()


def _md_page(ctx: CommandContext) -> Any:  # EditorPage | None
    view = ctx.view
    page = view.page if view is not None else None
    if page is None or not page.is_markdown:
        ctx.window.set_status_message("Not a Markdown tab")
        return None
    return page


@commands.command("markdown.toggle_preview", title="Markdown: Toggle Preview", kind="text")
def toggle_preview(ctx: CommandContext) -> None:
    """Markdown tab: switch between Edit and Preview (the tabs at the bottom); side by side →
    back to the editor alone. The preview is GitHub-style, highlights code, draws Mermaid
    diagrams and never touches the network."""
    page = _md_page(ctx)
    if page is not None:
        page.toggle_markdown()


@commands.command(
    "markdown.toggle_side_by_side", title="Markdown: Toggle Side-by-Side Preview", kind="text"
)
def toggle_side_by_side(ctx: CommandContext) -> None:
    """Markdown tab: editor and preview side by side (scrolling together) ⇄ Edit / Preview
    tabs at the bottom. New tabs start with `markdown.preview.layout`."""
    page = _md_page(ctx)
    if page is not None:
        page.toggle_markdown_layout()


@commands.command("view.show_problems", title="View: Show Problems Pane")
def show_problems(ctx: CommandContext) -> None:
    """Show the Problems pane (also: click the error / warning count in the status bar)."""
    ctx.window.panes.show("problems", True)
    ctx.window.after_layout_change()


@commands.command("view.set_syntax", title="View: Set Syntax…", kind="text")
def set_syntax(ctx: CommandContext, syntax: str | None = None) -> None:
    """Change the syntax (highlighting, comment tokens, per-syntax settings) of this view."""
    from untitled3000.core.syntax import all_syntaxes
    from untitled3000.ui.palette import QuickItem

    view = ctx.view
    if syntax is None:
        items = [
            QuickItem(s.name, "current" if s.id == view.buffer.syntax else "", s.id)
            for s in sorted(all_syntaxes(), key=lambda s: s.name.casefold())
        ]
        ctx.window.quick_panel().show(
            items,
            lambda it: ctx.window.run_command("view.set_syntax", {"syntax": it.payload}),
            placeholder="Syntax…",
        )
        return
    view.set_syntax(syntax)
    ctx.window.refresh_status()


@commands.command("view.set_indentation", title="View: Set Indentation…", kind="text")
def set_indentation(
    ctx: CommandContext, spaces: bool | None = None, size: int | None = None
) -> None:
    """Indent with spaces or tabs and set the width for this view."""
    from untitled3000.ui.palette import QuickItem

    view = ctx.view
    if spaces is None or size is None:
        items = [
            QuickItem(f"{'Spaces' if sp else 'Tabs'}: {n}", "", (sp, n))
            for sp in (True, False)
            for n in (2, 4, 8)
        ]
        ctx.window.quick_panel().show(
            items,
            lambda it: ctx.window.run_command(
                "view.set_indentation", {"spaces": it.payload[0], "size": it.payload[1]}
            ),
            placeholder="Indentation…",
        )
        return
    view.overrides["editor.translate_tabs_to_spaces"] = spaces
    view.set_override("editor.tab_size", size)
    ctx.window.refresh_status()


def _split(ctx: CommandContext, side: str) -> None:
    w = ctx.window
    nb = w.notebook
    page = nb.GetCurrentPage()
    if page is None or not nb.move_to_side(page, side):
        w.set_status_message("Split needs at least two tabs (the active one moves to a new group)")
        return
    _focus_active(ctx)


@commands.command(
    "view.split_right",
    title="View: Move Tab to Right Group",
    is_enabled=lambda c: c.window.notebook.GetPageCount() > 1,
)
def split_right(ctx: CommandContext) -> None:
    """Move the active tab to the group on its right — a new group when there is none (the
    tab's own group keeps its other tabs). Also: drag a tab to an edge of a group."""
    _split(ctx, "right")


@commands.command(
    "view.split_down",
    title="View: Move Tab to Bottom Group",
    is_enabled=lambda c: c.window.notebook.GetPageCount() > 1,
)
def split_down(ctx: CommandContext) -> None:
    """Move the active tab to the group below it — a new group when there is none."""
    _split(ctx, "bottom")


@commands.command("view.focus_group", is_enabled=lambda c: c.window.notebook.group_count() > 1)
def focus_group(ctx: CommandContext, direction: str = "next") -> None:
    """Focus another tab group: ``direction`` is ``left``, ``right``, ``top`` or
    ``bottom`` (the neighbouring group), ``next`` or ``previous`` (in display order,
    wrapping) or ``last`` (the group active before). Bind it with ``args``, e.g.
    ``{"direction": "left"}``."""
    if direction not in FOCUS_DIRECTIONS:
        ctx.window.set_status_message(
            f"view.focus_group: direction must be one of {', '.join(FOCUS_DIRECTIONS)}"
        )
        return
    if not ctx.window.notebook.focus_group(direction):
        ctx.window.set_status_message(f"No tab group {direction} of this one")


@commands.command("view.unsplit_all", title="View: Single Group")
def unsplit_all(ctx: CommandContext) -> None:
    """Merge all tab groups back into one."""
    ctx.window.notebook.UnsplitAll()
    _focus_active(ctx)


def _font_delta(ctx: CommandContext, delta: int | None) -> None:
    w = ctx.window
    w.font_delta = 0 if delta is None else getattr(w, "font_delta", 0) + delta
    for v in w.views():
        v.set_font_delta(w.font_delta)


@commands.command("view.font_bigger", title="View: Increase Font Size")
def font_bigger(ctx: CommandContext) -> None:
    """Increase the font size in all tabs (this session only)."""
    _font_delta(ctx, 1)


@commands.command("view.font_smaller", title="View: Decrease Font Size")
def font_smaller(ctx: CommandContext) -> None:
    """Decrease the font size in all tabs (this session only)."""
    _font_delta(ctx, -1)


@commands.command("view.font_reset", title="View: Reset Font Size")
def font_reset(ctx: CommandContext) -> None:
    """Reset the font size changed with Ctrl+= / Ctrl+-."""
    _font_delta(ctx, None)


@commands.command(
    "view.toggle_fullscreen",
    title="View: Toggle Full Screen",
    is_checked=lambda c: c.window.IsFullScreen(),
)
def toggle_fullscreen(ctx: CommandContext) -> None:
    """Toggle full-screen mode."""
    ctx.window.ShowFullScreen(not ctx.window.IsFullScreen())
