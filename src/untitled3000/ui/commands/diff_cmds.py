"""Diff view commands (``ui/diffview``): layout, whitespace, navigation, staging from the
diff, open in the editor, the text form, compare with a branch, a blame line's commit."""

from __future__ import annotations

from typing import Any

from untitled3000.core.commands import CommandContext, CommandSet

commands = CommandSet(owner="builtin")


def _tab(ctx: CommandContext) -> Any:  # ui.diffview.tab.DiffTab | None
    from untitled3000.ui import diffview

    return diffview.active_tab(ctx.window)


def _has_tab(ctx: CommandContext) -> bool:
    return _tab(ctx) is not None


def _can(op: str) -> Any:
    def check(ctx: CommandContext) -> bool:
        tab = _tab(ctx)
        return tab is not None and bool(tab.controller.caps.get(op))

    return check


# -- view ----------------------------------------------------------------------------------
@commands.command(
    "diff.toggle_layout",
    title="Diff: Toggle Layout (Unified / Split)",
    is_enabled=_has_tab,
    is_checked=lambda c: (t := _tab(c)) is not None and t.controller.layout == "split",
)
def toggle_layout(ctx: CommandContext, layout: str | None = None) -> None:
    """Switch the active diff tab between the unified view (one column, removed lines above
    the added ones) and the split view (old file left, new file right). `layout`:
    `"unified"` / `"split"`. New tabs start with `diff.layout`."""
    tab = _tab(ctx)
    if tab is not None:
        tab.controller.set_layout(layout)


@commands.command(
    "diff.toggle_ignore_whitespace",
    title="Diff: Toggle Ignore Whitespace",
    is_enabled=_has_tab,
    is_checked=lambda c: (t := _tab(c)) is not None and t.controller.ignore_whitespace,
)
def toggle_ignore_whitespace(ctx: CommandContext) -> None:
    """Hide changes that only add, remove or change whitespace (also line endings) in the
    active diff tab. While it is on, single lines and hunks cannot be staged (the whole
    file still can). New tabs start with `diff.ignore_whitespace`."""
    tab = _tab(ctx)
    if tab is not None:
        tab.controller.set_ignore_whitespace()


@commands.command("diff.refresh", title="Diff: Refresh", is_enabled=_has_tab)
def refresh(ctx: CommandContext) -> None:
    """Load the active diff tab again (it also refreshes by itself when the repository
    changes or the file is saved)."""
    tab = _tab(ctx)
    if tab is not None:
        tab.controller.refresh(keep=True)


# -- navigation ----------------------------------------------------------------------------
def _nav(ctx: CommandContext, what: str, direction: int) -> None:
    tab = _tab(ctx)
    if tab is not None:
        tab.controller.nav(what, direction)


@commands.command("diff.next_change", title="Diff: Next Change", is_enabled=_has_tab)
def next_change(ctx: CommandContext) -> None:
    """Move the diff tab's cursor to the next change block and centre it (the status bar
    says which one: *Change 3 of 7*)."""
    _nav(ctx, "change", 1)


@commands.command("diff.prev_change", title="Diff: Previous Change", is_enabled=_has_tab)
def prev_change(ctx: CommandContext) -> None:
    """Move the diff tab's cursor to the previous change block."""
    _nav(ctx, "change", -1)


@commands.command("diff.next_comment", title="Diff: Next Comment", is_enabled=_has_tab)
def next_comment(ctx: CommandContext) -> None:
    """Move the diff tab's cursor to the next review comment thread (pull / merge request
    diffs)."""
    _nav(ctx, "comment", 1)


@commands.command("diff.prev_comment", title="Diff: Previous Comment", is_enabled=_has_tab)
def prev_comment(ctx: CommandContext) -> None:
    """Move the diff tab's cursor to the previous review comment thread."""
    _nav(ctx, "comment", -1)


# -- staging -------------------------------------------------------------------------------
@commands.command("diff.stage_selection", title="Diff: Stage Selection", is_enabled=_can("stage"))
def stage_selection(ctx: CommandContext) -> None:
    """Stage the selected lines of the diff tab (select them in the line-number gutter);
    without a selection the hunk at the cursor."""
    tab = _tab(ctx)
    if tab is not None:
        tab.controller.stage_selection("stage")


@commands.command(
    "diff.unstage_selection", title="Diff: Unstage Selection", is_enabled=_can("unstage")
)
def unstage_selection(ctx: CommandContext) -> None:
    """Unstage the selected lines of a staged diff (*Diff File (Staged)*); without a
    selection the hunk at the cursor."""
    tab = _tab(ctx)
    if tab is not None:
        tab.controller.stage_selection("unstage")


@commands.command(
    "diff.discard_selection", title="Diff: Discard Selection…", is_enabled=_can("discard")
)
def discard_selection(ctx: CommandContext) -> None:
    """Throw away the selected changed lines in the file (asks first); without a selection
    the hunk at the cursor."""
    tab = _tab(ctx)
    if tab is not None:
        tab.controller.stage_selection("discard")


# -- other views ---------------------------------------------------------------------------
@commands.command("diff.open_in_editor", title="Diff: Open in Editor", is_enabled=_has_tab)
def open_in_editor(ctx: CommandContext) -> None:
    """Open the diff's file in the editor at the cursor line (a removed line goes to the
    nearest line of the new version); the old version of a deleted file opens read-only.
    Double-click / Enter on a line does the same."""
    tab = _tab(ctx)
    if tab is not None:
        tab.controller.open_in_editor()


@commands.command("diff.as_text", title="Diff: Show as Text", is_enabled=_has_tab)
def as_text(ctx: CommandContext) -> None:
    """Show the active diff tab's diff as a unified diff in a read-only text tab (the view
    of earlier versions; copy it, save it as a patch)."""
    tab = _tab(ctx)
    if tab is not None:
        tab.controller.as_text()


# -- pull / merge requests -------------------------------------------------------------------
def _review(ctx: CommandContext) -> Any:  # ui.diffview.review.ReviewController | None
    tab = _tab(ctx)
    return tab.review if tab is not None else None


def _can_comment(ctx: CommandContext) -> bool:
    tab = _tab(ctx)
    return tab is not None and tab.review is not None and bool(tab.controller.caps.get("comment"))


def _has_viewed(ctx: CommandContext) -> bool:
    r = _review(ctx)
    return r is not None and r.data is not None and r.data.viewed is not None


@commands.command(
    "diff.comment_selection", title="Diff: Comment on Selection", is_enabled=_can_comment
)
def comment_selection(ctx: CommandContext) -> None:
    """Open the comment box under the selected lines of a pull / merge request diff (else
    the cursor line) — the `c` key inside the diff does the same. Send it as a single
    comment or add it to your pending review."""
    r = _review(ctx)
    if r is not None:
        r.comment_selection()


def _can_expand(ctx: CommandContext) -> bool:
    r = _review(ctx)
    return r is not None and r.can_expand()


@commands.command(
    "diff.expand_gap", title="Diff: Load 10 More Lines into Gap", is_enabled=_can_expand
)
def expand_gap(ctx: CommandContext, direction: str = "down") -> None:
    """Load ten more lines of the file into the gap at the cursor of a pull / merge request
    diff that shows only the changed parts (its commits are not in your repository) — the
    arrows on the gap row do the same; without the cursor on a gap the next gap below it.
    `direction`: `"down"` (from the hunk above, the default) or `"up"` (from the hunk
    below). The lines come from the host once per file."""
    r = _review(ctx)
    if r is not None:
        r.expand_at_cursor("up" if direction == "up" else "down")


@commands.command(
    "diff.expand_gap_all", title="Diff: Load All Lines into Gap", is_enabled=_can_expand
)
def expand_gap_all(ctx: CommandContext) -> None:
    """Load every line of the gap at the cursor (else the next gap below it) of a pull /
    merge request diff that shows only the changed parts; the gap row disappears."""
    r = _review(ctx)
    if r is not None:
        r.expand_at_cursor("all")


@commands.command(
    "diff.toggle_viewed",
    title="Diff: Toggle Viewed",
    is_enabled=_has_viewed,
    is_checked=lambda c: _has_viewed(c) and _review(c).data.viewed == "viewed",
)
def toggle_viewed(ctx: CommandContext) -> None:
    """Mark the file of a pull / merge request diff as viewed, or as not viewed (the `v`
    key inside the diff). GitHub keeps the mark on the pull request; GitLab marks are kept
    by the editor for this project and show as changed when the file's diff changes."""
    r = _review(ctx)
    if r is not None:
        r.toggle_viewed()


# -- other sources -------------------------------------------------------------------------
def _file(ctx: CommandContext) -> tuple[Any, str] | None:
    """(repository state, path) of the active editor tab or diff tab."""
    tab = _tab(ctx)
    if tab is not None and tab.state is not None:
        return tab.state, tab.controller.source.path
    if ctx.view is None:
        ctx.window.set_status_message("Open a file of a git repository first")
        return None
    return ctx.window.git.file_of(ctx.view)


def _has_file(ctx: CommandContext) -> bool:
    return ctx.view is not None or _has_tab(ctx)


@commands.command(
    "diff.compare_with_branch", title="Diff: Compare File with Branch…", is_enabled=_has_file
)
def compare_with_branch(ctx: CommandContext, branch: str | None = None) -> None:
    """Pick a branch and show what the current branch changed in this file since it left
    that branch (`git diff <branch>...HEAD`, like a pull request: from the merge base).
    `branch`: compare with this one without asking."""
    from untitled3000.ui import diffview
    from untitled3000.ui.diffview.sources import Compare
    from untitled3000.ui.palette import QuickItem

    found = _file(ctx)
    if found is None:
        return
    st, rel = found
    w = ctx.window
    status = st.status
    head = "HEAD"
    if status is not None:
        head = status.branch.head or (status.branch.oid or "HEAD")[:7]

    def compare(name: str) -> None:
        diffview.open_source(w, Compare(st.repo, name, "HEAD", rel, head_label=head), st)

    if branch is not None:
        compare(branch)
        return

    def show(branches: list[Any]) -> None:
        items = []
        for b in branches:
            if b.symref or b.current:
                continue
            hint = "remote" if b.is_remote else ""
            if b.subject:
                hint = f"{hint} · {b.subject[:50]}" if hint else b.subject[:50]
            items.append(QuickItem(b.name, hint, b))
        if not items:
            w.set_status_message("No other branches")
            return
        w.quick_panel().show(
            items, lambda it: compare(it.payload.name), placeholder=f"Compare {rel} with branch…"
        )

    w.git.hub.run(st, st.repo.branches(), on_done=show, refresh=False)


def _has_git_view(ctx: CommandContext) -> bool:
    return ctx.view is not None and getattr(ctx.view, "git_doc", None) is not None


@commands.command(
    "diff.show_commit_file",
    title="Diff: Show Commit Diff of This Line",
    is_enabled=_has_git_view,
)
def show_commit_file(ctx: CommandContext) -> None:
    """Blame the caret line and show what its commit changed in this file, with the cursor
    on that line (the commit's version of the file: lines may have moved since)."""
    from untitled3000.ui import diffview
    from untitled3000.ui.diffview.sources import CommitFile
    from untitled3000.ui.git.model import encode_text

    view = ctx.view
    w = ctx.window
    found = w.git.file_of(view)
    if found is None or view is None:
        return
    st, rel = found
    line = view.GetCurrentLine()
    doc = view.git_doc

    def show(bl: Any) -> None:
        if bl is None:
            w.set_status_message("No commit for this line (a new or untracked file?)")
            return
        if bl.uncommitted:
            w.set_status_message("This line is not committed yet")
            return
        source = CommitFile(st.repo, bl.oid, bl.filename or rel)
        diffview.open_source(w, source, st, reveal=("new", bl.orig_line + 1))

    if doc.blame is not None and doc.blame_counter == view.change_counter:
        show(doc.blame.get(line))
        return
    fmt = view.buffer.fmt
    contents = encode_text(("\ufeff" if fmt.bom else "") + view.GetText(), fmt.encoding)

    def blamed(lines: list[Any]) -> None:
        show(next((b for b in lines if b.line == line), None))

    w.git.hub.run(st, st.repo.blame(rel, contents=contents), on_done=blamed, refresh=False)
