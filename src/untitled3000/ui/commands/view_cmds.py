"""View/window commands: tabs, toggles, font size, fullscreen."""

from __future__ import annotations

from typing import Any

from untitled3000.core.commands import CommandContext, CommandSet

commands = CommandSet(owner="builtin")


def _tabs(ctx: CommandContext) -> int:
    return ctx.window.active_notebook().GetPageCount()


def _focus_active(ctx: CommandContext) -> None:
    view = ctx.window.active_view()  # None: documentation tab, restored tab still loading
    if view is not None:
        view.SetFocus()


@commands.command("view.next_tab", title="View: Next Tab", is_enabled=lambda c: _tabs(c) > 1)
def next_tab(ctx: CommandContext) -> None:
    """Switch to the next tab."""
    nb = ctx.window.active_notebook()
    nb.SetSelection((nb.GetSelection() + 1) % nb.GetPageCount())
    _focus_active(ctx)


@commands.command("view.prev_tab", title="View: Previous Tab", is_enabled=lambda c: _tabs(c) > 1)
def prev_tab(ctx: CommandContext) -> None:
    """Switch to the previous tab."""
    nb = ctx.window.active_notebook()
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
    nb = ctx.window.active_notebook()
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


def _sticky_scroll_on(ctx: CommandContext) -> bool:
    from untitled3000.core.sticky_scroll import DEFAULT_ENABLED

    if ctx.view is not None:
        if ctx.view.no_sticky_scroll:
            return False
        return bool(ctx.view.setting("editor.sticky_scroll", DEFAULT_ENABLED))
    return bool(ctx.window.app.settings.get("editor.sticky_scroll", DEFAULT_ENABLED))


@commands.command(
    "view.toggle_sticky_scroll",
    title="View: Toggle Sticky Scroll",
    is_checked=_sticky_scroll_on,
    is_enabled=lambda c: c.view is None or not c.view.no_sticky_scroll,
)
def toggle_sticky_scroll(ctx: CommandContext) -> None:
    """Turn sticky scroll (the header lines of the scopes around the top line, pinned at the
    top of the editor) on or off. Changes ``editor.sticky_scroll`` in the user settings, so
    it applies to every tab; a syntax-specific value in the settings still wins for that
    syntax. Disabled in the diff view of a Claude proposal, which never has it."""
    window = ctx.window
    app = window.app
    new = not _sticky_scroll_on(ctx)
    loader = app.settings_loader
    fut = app.plugins.settings_writer.write(
        loader.user_file,
        ["editor", "sticky_scroll"],
        new,
        scope="user",
        after=loader.read_user_layer,
    )

    def applied(out: tuple[bool, Any]) -> None:
        changed, (data, errors) = out
        if changed:
            loader.set_user_layer(data, errors)  # every tab re-reads its settings

    def done(f: Any) -> None:
        exc = f.exception()
        if exc is not None:
            app.dispatcher.post(lambda: window.show_error(f"Could not save the setting: {exc}"))
        else:
            out = f.result()
            app.dispatcher.post(lambda: applied(out))

    fut.add_done_callback(done)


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


def _preview_page(ctx: CommandContext) -> Any:  # EditorPage | None
    view = ctx.view
    page = view.page if view is not None else None
    if page is None or page.previews.provider is None:
        ctx.window.set_status_message("No preview for this tab")
        return None
    return page


@commands.command("view.toggle_preview", title="View: Toggle Preview", kind="text")
def toggle_preview(ctx: CommandContext) -> None:
    """Show / hide the preview of this tab — the Markdown preview, or a plugin's (a preview
    provider). Edit / Preview tabs at the bottom: switch between them; side by side → back
    to the editor alone; a preview shown all the time (a plugin's choice): collapse /
    expand it. The Markdown preview is GitHub-style, highlights code, draws Mermaid
    diagrams and never touches the network."""
    page = _preview_page(ctx)
    if page is not None:
        page.previews.toggle()


@commands.command(
    "view.toggle_preview_layout", title="View: Toggle Side-by-Side Preview", kind="text"
)
def toggle_preview_layout(ctx: CommandContext) -> None:
    """Editor and preview together — side by side, or the preview below the editor (the
    provider decides) — ⇄ Edit / Preview tabs at the bottom. Markdown tabs start with
    `markdown.preview.layout`; each tab remembers its choice (also in the session)."""
    page = _preview_page(ctx)
    if page is not None and not page.previews.toggle_layout():
        ctx.window.set_status_message("This preview is always shown next to the editor")


@commands.command("view.toggle_preview_panel", title="View: Toggle Preview Panel", kind="text")
def toggle_preview_panel(ctx: CommandContext) -> None:
    """Collapse / expand the preview panel of a preview shown next to the editor all the
    time (a plugin's choice); in other tabs the same as *Toggle Preview*."""
    page = _preview_page(ctx)
    if page is not None:
        page.previews.toggle_panel()


@commands.command("view.choose_preview", title="View: Choose Preview…", kind="text")
def choose_preview(ctx: CommandContext, provider: str | None = None) -> None:
    """Pick which preview this tab shows when several apply to it (e.g. the Markdown
    preview and a plugin's), and show it. `provider`: `markdown` or
    `<plugin>.<provider id>`; without it, a list."""
    from untitled3000.ui.palette import QuickItem

    view = ctx.view
    page = view.page if view is not None else None
    reg = getattr(ctx.window.app, "previews", None)
    if view is None or page is None or reg is None:
        return
    if provider is not None:
        if not page.previews.choose(provider):
            ctx.window.set_status_message(f"No preview {provider!r} for this tab")
        return
    found = page.previews.candidates()  # content conditions included (API 1.3.0)
    if not found:
        ctx.window.set_status_message("No preview for this tab")
        return
    current = page.previews.provider
    items = [
        QuickItem(p.title, "current" if p is current else (p.plugin or "built in"), p.key)
        for p in found
    ]
    ctx.window.quick_panel().show(
        items,
        lambda it: ctx.window.run_command("view.choose_preview", {"provider": it.payload}),
        placeholder="Preview…",
    )


# the Markdown names of 0.3 (key maps and menus may still use them)
@commands.command("markdown.toggle_preview", kind="text")
def markdown_toggle_preview(ctx: CommandContext) -> None:
    """Alias of `view.toggle_preview` (kept for key maps and menus)."""
    toggle_preview(ctx)


@commands.command("markdown.toggle_side_by_side", kind="text")
def markdown_toggle_side_by_side(ctx: CommandContext) -> None:
    """Alias of `view.toggle_preview_layout` (kept for key maps and menus)."""
    toggle_preview_layout(ctx)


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
    nb = w.active_notebook()
    page = nb.GetCurrentPage()
    if page is None or not nb.move_to_side(page, side):
        w.set_status_message("Split needs at least two tabs (the active one moves to a new group)")
        return
    _focus_active(ctx)


@commands.command(
    "view.split_right",
    title="View: Move Tab to Right Group",
    is_enabled=lambda c: c.window.active_notebook().GetPageCount() > 1,
)
def split_right(ctx: CommandContext) -> None:
    """Move the active tab to the group on its right — a new group when there is none (the
    tab's own group keeps its other tabs). Also: drag a tab to an edge of a group."""
    _split(ctx, "right")


@commands.command(
    "view.split_down",
    title="View: Move Tab to Bottom Group",
    is_enabled=lambda c: c.window.active_notebook().GetPageCount() > 1,
)
def split_down(ctx: CommandContext) -> None:
    """Move the active tab to the group below it — a new group when there is none."""
    _split(ctx, "bottom")


@commands.command("view.unsplit_all", title="View: Single Group")
def unsplit_all(ctx: CommandContext) -> None:
    """Merge all tab groups back into one."""
    ctx.window.active_notebook().UnsplitAll()
    _focus_active(ctx)


@commands.command(
    "view.focus_group", is_enabled=lambda c: c.window.active_notebook().group_count() > 1
)
def focus_group(ctx: CommandContext, direction: str = "next", group: int | None = None) -> None:
    """Focus another tab group: ``direction`` is ``left``, ``right``, ``up`` or ``down`` (the
    group on that side, by the groups' positions on screen), ``next`` (display order,
    wrapping around) or ``previous`` (the group active before) — the directions of the
    plugin API's ``Window.focus_group``; or ``group``: an index in display order (0 = the
    first). Bind it with ``args``, e.g. ``{"direction": "left"}`` or ``{"group": 0}``."""
    from untitled3000.core.group_nav import DIRECTIONS
    from untitled3000.ui.group_focus import focus_group as focus

    w = ctx.window
    if group is not None:
        if isinstance(group, bool) or not isinstance(group, int):
            w.set_status_message("view.focus_group: group must be a number (0 = the first)")
        elif not focus(w, group, w.active_notebook()):
            count = w.active_notebook().group_count()
            w.set_status_message(f"No tab group {group} (there are {count})")
        return
    if direction not in DIRECTIONS:
        w.set_status_message(f"view.focus_group: direction must be one of {', '.join(DIRECTIONS)}")
    elif not focus(w, direction, w.active_notebook()):  # type: ignore[arg-type]  # checked above
        w.set_status_message(f"No tab group {direction} of this one")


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
