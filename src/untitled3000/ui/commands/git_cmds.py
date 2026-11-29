"""Git commands: stage / unstage / discard, hunks at the caret, diffs, commit, branches,
remotes, inline blame, merge conflicts, the command log (``ui/git/bridge.py``)."""

from __future__ import annotations

from typing import Any

from untitled3000.core.commands import CommandContext, CommandSet

commands = CommandSet(owner="builtin")


def _git(ctx: CommandContext) -> Any:  # ui.git.bridge.GitBridge
    return ctx.window.git


def _has_view(ctx: CommandContext) -> bool:
    return ctx.view is not None


def _show_pane(ctx: CommandContext) -> Any:  # GitPane
    w = ctx.window
    w.panes.show("git", True)
    w.after_layout_change()
    return w.git.pane


@commands.command(
    "view.toggle_git",
    title="View: Toggle Changes Pane",
    is_checked=lambda c: c.window.panes.is_shown("git"),
)
def toggle_git(ctx: CommandContext) -> None:
    """Show/hide the git Changes pane: branch, merge conflicts / staged / unstaged /
    untracked files with their hunks, stage / unstage / discard, commit (Amend), fetch / pull
    / push. Dockable/floating like every pane."""
    ctx.window.panes.toggle("git")
    ctx.window.after_layout_change()


# -- files ---------------------------------------------------------------------------------
@commands.command("git.stage_file", title="Git: Stage File", is_enabled=_has_view)
def stage_file(ctx: CommandContext) -> None:
    """Stage the active tab's file as saved on disk (`git add`; also marks a conflicted file
    resolved)."""
    git = _git(ctx)
    found = git.file_of(ctx.view)
    if found is not None:
        git.stage(found[0], [found[1]])


@commands.command("git.unstage_file", title="Git: Unstage File", is_enabled=_has_view)
def unstage_file(ctx: CommandContext) -> None:
    """Take the active tab's file out of the index (back to the committed version; the file
    itself is not touched)."""
    git = _git(ctx)
    found = git.file_of(ctx.view)
    if found is not None:
        git.unstage(found[0], [found[1]])


@commands.command("git.discard_file", title="Git: Discard File Changes…", is_enabled=_has_view)
def discard_file(ctx: CommandContext) -> None:
    """Throw away the unstaged changes of the active tab's file (back to the staged version;
    asks first; an untracked file is deleted only after an explicit confirmation)."""
    git = _git(ctx)
    found = git.file_of(ctx.view)
    if found is not None:
        git.discard(found[0], [found[1]])


# -- hunks at the caret ----------------------------------------------------------------------
@commands.command("git.stage_hunk", title="Git: Stage Hunk at Caret", is_enabled=_has_view)
def stage_hunk(ctx: CommandContext) -> None:
    """Stage the change (hunk) under the caret — the saved file's version of it."""
    _git(ctx).hunk_at_caret(ctx.view, "stage")


@commands.command("git.unstage_hunk", title="Git: Unstage Hunk at Caret", is_enabled=_has_view)
def unstage_hunk(ctx: CommandContext) -> None:
    """Unstage the staged change (hunk) at the caret's line."""
    _git(ctx).hunk_at_caret(ctx.view, "unstage")


@commands.command("git.discard_hunk", title="Git: Discard Hunk at Caret…", is_enabled=_has_view)
def discard_hunk(ctx: CommandContext) -> None:
    """Revert the unstaged change (hunk) under the caret in the file (asks first)."""
    _git(ctx).hunk_at_caret(ctx.view, "discard")


@commands.command("git.next_change", title="Git: Next Change", is_enabled=_has_view)
def next_change(ctx: CommandContext) -> None:
    """Move the caret to the next changed block marked in the gutter (wraps around)."""
    _git(ctx).next_change(ctx.view, True)


@commands.command("git.prev_change", title="Git: Previous Change", is_enabled=_has_view)
def prev_change(ctx: CommandContext) -> None:
    """Move the caret to the previous changed block marked in the gutter (wraps around)."""
    _git(ctx).next_change(ctx.view, False)


# -- diffs ----------------------------------------------------------------------------------
@commands.command("git.diff_file", title="Git: Diff File", is_enabled=_has_view)
def diff_file(ctx: CommandContext, staged: bool = False) -> None:
    """Open the unified diff of the active tab's file (unstaged changes: index → saved file)
    in a read-only tab; `staged: true` shows the staged changes instead."""
    _git(ctx).diff_file(ctx.view, staged=staged)


@commands.command("git.diff_file_staged", title="Git: Diff File (Staged)", is_enabled=_has_view)
def diff_file_staged(ctx: CommandContext) -> None:
    """Open the diff of the active tab's staged changes (last commit → index) in a tab."""
    _git(ctx).diff_file(ctx.view, staged=True)


# -- commit -----------------------------------------------------------------------------------
@commands.command("git.commit", title="Git: Commit…")
def commit(ctx: CommandContext, message: str | None = None, amend: bool = False) -> None:
    """Commit the staged changes: shows the Changes pane with the cursor in the message box
    (Ctrl+Enter commits). With `message` it commits right away."""
    git = _git(ctx)
    st = git.need_state()
    if st is None:
        return
    if message is not None:
        git.commit(st, message, amend=amend)
        return
    pane = _show_pane(ctx)
    if amend:
        pane.set_amend(True)
    pane.focus_message()


@commands.command("git.amend", title="Git: Amend Last Commit…")
def amend(ctx: CommandContext) -> None:
    """Replace the last commit: the Changes pane opens with Amend checked and the last
    message filled in; staged changes are added to the commit."""
    git = _git(ctx)
    if git.need_state() is None:
        return
    pane = _show_pane(ctx)
    pane.set_amend(True)
    pane.focus_message()


# -- branches ------------------------------------------------------------------------------
@commands.command("git.checkout_branch", title="Git: Switch Branch…")
def checkout_branch(ctx: CommandContext, name: str | None = None) -> None:
    """Switch to another branch (quick panel of local and remote branches; a remote one is
    checked out as a local branch tracking it). Also: click the branch in the status bar."""
    from untitled3000.ui.palette import QuickItem

    git = _git(ctx)
    st = git.need_state()
    if st is None:
        return
    if name is not None:
        git.checkout(st, name)
        return
    w = ctx.window

    def show(branches: list[Any]) -> None:
        items = [QuickItem("+ Create New Branch…", "", None)]
        for b in branches:
            if b.symref:
                continue
            if b.is_remote:
                hint = "remote"
            elif b.current:
                hint = "current"
            else:
                ab = []
                if b.ahead:
                    ab.append(f"↑{b.ahead}")
                if b.behind:
                    ab.append(f"↓{b.behind}")
                hint = " ".join(ab)
            if b.subject:
                hint = f"{hint} · {b.subject[:50]}" if hint else b.subject[:50]
            items.append(QuickItem(b.name, hint, b))

        def chosen(it: QuickItem) -> None:
            b = it.payload
            if b is None:
                w.run_command("git.create_branch")
            elif not b.current:
                git.checkout(st, b.name)

        w.quick_panel().show(items, chosen, placeholder="Switch to branch…")

    git.hub.run(st, st.repo.branches(), on_done=show, refresh=False)


@commands.command("git.create_branch", title="Git: Create Branch…")
def create_branch(ctx: CommandContext, name: str | None = None) -> None:
    """Create a branch at the current commit and switch to it (asks for the name)."""
    from untitled3000.ui.git import dialogs

    git = _git(ctx)
    st = git.need_state()
    if st is None:
        return
    if name is None:
        name = dialogs.ask_text(ctx.window, "New branch name:")
        if not name:
            return
    git.create_branch(st, name)


# -- remotes --------------------------------------------------------------------------------
@commands.command("git.fetch", title="Git: Fetch")
def fetch(ctx: CommandContext) -> None:
    """Fetch every remote (`git fetch --all --prune`), progress in the status bar."""
    git = _git(ctx)
    st = git.need_state()
    if st is not None:
        git.fetch(st)


@commands.command("git.pull", title="Git: Pull")
def pull(ctx: CommandContext) -> None:
    """Pull the current branch from its upstream (merge or rebase as configured in git)."""
    git = _git(ctx)
    st = git.need_state()
    if st is not None:
        git.pull(st)


@commands.command("git.push", title="Git: Push")
def push(ctx: CommandContext) -> None:
    """Push the current branch (the first push of a new branch sets its upstream)."""
    git = _git(ctx)
    st = git.need_state()
    if st is not None:
        git.push(st)


@commands.command("git.refresh", title="Git: Refresh Status")
def refresh(ctx: CommandContext) -> None:
    """Re-read the repository status now (it also refreshes by itself after saves, git
    commands and every few seconds while the window is active)."""
    git = _git(ctx)
    st = git.need_state()
    if st is not None:
        git.hub.refresh(st, delay=0)


# -- transparency ---------------------------------------------------------------------------
@commands.command("git.show_commands", title="Git: Show Git Commands")
def show_commands(ctx: CommandContext) -> None:
    """List the git (and gh / glab) commands the editor ran, newest first: the command, when,
    how long, the result and exit code; below it the first error line and where it ran
    (``WSL <distro> · <folder>`` inside WSL). Failed ones are marked ✗; the mouse on a row
    shows everything about it. Choosing one copies its command line to the clipboard (inside
    WSL as ``wsl.exe -d <distro> --cd <folder> …``; never the environment)."""
    import wx

    from untitled3000.ui.git.model import (
        command_detail,
        command_details,
        command_failed,
        command_hint,
        command_text,
    )
    from untitled3000.ui.palette import QuickItem

    hub = _git(ctx).hub
    records = list(reversed(hub.runner.log.entries())) if hub._runner is not None else []
    if not records:
        ctx.window.set_status_message("No git commands yet")
        return
    items = [
        QuickItem(
            command_text(r),
            command_hint(r),
            r,
            detail=command_detail(r),
            tooltip=command_details(r),
            alert=command_failed(r),
        )
        for r in records
    ]

    def chosen(it: QuickItem) -> None:
        if wx.TheClipboard.Open():
            try:
                wx.TheClipboard.SetData(wx.TextDataObject(it.payload.command_line))
            finally:
                wx.TheClipboard.Close()
            ctx.window.set_status_message("Copied the git command")

    ctx.window.quick_panel().show(items, chosen, placeholder="Git commands run by the editor…")


@commands.command(
    "git.blame_toggle",
    title="Git: Toggle Inline Blame",
    is_checked=lambda c: c.window.git.blame_on(),
)
def blame_toggle(ctx: CommandContext) -> None:
    """Show/hide who last changed the caret line, when and why (at the end of the line) in
    this window; the default is `git.blame_inline`."""
    _git(ctx).toggle_blame()


# -- conflicts --------------------------------------------------------------------------------
@commands.command("git.next_conflict", title="Git: Next Merge Conflict", is_enabled=_has_view)
def next_conflict(ctx: CommandContext) -> None:
    """Move to the next `<<<<<<<` conflict block in this file (wraps around)."""
    _git(ctx).next_conflict(ctx.view, True)


@commands.command("git.prev_conflict", title="Git: Previous Merge Conflict", is_enabled=_has_view)
def prev_conflict(ctx: CommandContext) -> None:
    """Move to the previous conflict block in this file (wraps around)."""
    _git(ctx).next_conflict(ctx.view, False)


@commands.command("git.accept_ours", title="Git: Accept Ours (Current)", kind="text")
def accept_ours(ctx: CommandContext) -> None:
    """Resolve the conflict at the caret with our side (the upper block, `<<<<<<<` …
    `=======`); one undo step. Saving a file without conflicts left stages it."""
    _git(ctx).accept(ctx.view, "ours")


@commands.command("git.accept_theirs", title="Git: Accept Theirs (Incoming)", kind="text")
def accept_theirs(ctx: CommandContext) -> None:
    """Resolve the conflict at the caret with their side (the lower block, `=======` …
    `>>>>>>>`); one undo step."""
    _git(ctx).accept(ctx.view, "theirs")


@commands.command("git.accept_both", title="Git: Accept Both", kind="text")
def accept_both(ctx: CommandContext) -> None:
    """Resolve the conflict at the caret by keeping both sides (ours, then theirs); one
    undo step."""
    _git(ctx).accept(ctx.view, "both")
