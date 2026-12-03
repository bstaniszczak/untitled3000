"""Code review commands: GitHub pull requests / GitLab merge requests of the window's
repository (``ui/forge/bridge.py``; menu **Code Review**)."""

from __future__ import annotations

from typing import Any

from untitled3000.core.commands import CommandContext, CommandSet, has_view

commands = CommandSet(owner="builtin")


def _forge(ctx: CommandContext) -> Any:  # ui.forge.bridge.ForgeBridge
    return ctx.window.forge


# -- pane / change requests ----------------------------------------------------------------
@commands.command(
    "forge.toggle_pane",
    title="Code Review: Toggle Pull Requests Pane",
    is_checked=lambda c: c.window.panes.is_shown("review"),
)
def toggle_pane(ctx: CommandContext) -> None:
    """Show/hide the Code Review pane ("Pull Requests" on GitHub, "Merge Requests" on
    GitLab): the list with filters, the current branch's one first, and the selected one's
    details — reviewers, approvals, checks / pipeline, description, review threads and the
    conversation. Also: click the pull request in the status bar."""
    _forge(ctx).toggle_pane()


@commands.command("forge.refresh", title="Code Review: Refresh")
def refresh(ctx: CommandContext) -> None:
    """Reload the current branch's pull / merge request (threads, checks, your pending
    review) and the pane now, and bring open pull / merge request diff tabs up to their
    latest version. It also reloads by itself after a checkout and every
    `forge.refresh_seconds` while the window is active."""
    _forge(ctx).refresh()


# -- review requests waiting for me ---------------------------------------------------------
@commands.command(
    "forge.pick_waiting_review", title="Code Review: Go to Review Request Waiting for Me…"
)
def pick_waiting_review(ctx: CommandContext) -> None:
    """A quick panel with every pull / merge request waiting for your review, across all
    repositories of every GitHub / GitLab host your `gh` / `glab` is logged in to. One of the
    window's repository opens in the Pull / Merge Requests pane, another one in the browser.
    Also: click the "N to review" counter in the status bar."""
    _forge(ctx).inbox.pick()


@commands.command(
    "forge.show_waiting_reviews", title="Code Review: Show Pull Requests Waiting for My Review"
)
def show_waiting_reviews(ctx: CommandContext) -> None:
    """Show the Pull / Merge Requests pane filtered to the ones of this repository waiting
    for your review (open, you are a requested reviewer, and you have no current review or
    approval — a re-request counts as waiting again)."""
    _forge(ctx).inbox.show_here()


@commands.command("forge.refresh_review_requests", title="Code Review: Refresh Review Requests")
def refresh_review_requests(ctx: CommandContext) -> None:
    """Look for review requests waiting for you now (also on hosts that are backing off
    after errors), and read the hosts `gh` / `glab` are logged in to again. Otherwise this
    runs in the background every `forge.review_poll_seconds`."""
    _forge(ctx).inbox.refresh()


@commands.command("forge.create", title="Code Review: Create Pull Request…")
def create(ctx: CommandContext) -> None:
    """Create a pull request (GitHub) / merge request (GitLab) from the current branch:
    target branch (default: the repository's default branch), title (default: the last
    commit's subject), description, draft, reviewers, labels. A branch that is not pushed
    (or has unpushed commits) is pushed only after you confirm "Push and create"."""
    _forge(ctx).create()


@commands.command("forge.checkout", title="Code Review: Check Out Pull Request…")
def checkout(ctx: CommandContext) -> None:
    """Check out the selected pull / merge request's branch (pane shown), else pick one of
    the open ones. Asks first when the working tree has uncommitted changes."""
    _forge(ctx).checkout()


@commands.command("forge.open_in_browser", title="Code Review: Open Pull Request in Browser")
def open_in_browser(ctx: CommandContext) -> None:
    """Open the selected pull / merge request (pane shown), else the current branch's, on
    GitHub / GitLab in the default browser."""
    _forge(ctx).open_in_browser()


@commands.command("forge.mark_ready", title="Code Review: Mark Ready for Review")
def mark_ready(ctx: CommandContext) -> None:
    """Turn the selected / current branch's draft pull / merge request into a normal one
    (GitLab: removes the `Draft:` title prefix)."""
    _forge(ctx).set_draft(None, False)


@commands.command("forge.mark_draft", title="Code Review: Convert to Draft")
def mark_draft(ctx: CommandContext) -> None:
    """Turn the selected / current branch's pull / merge request back into a draft."""
    _forge(ctx).set_draft(None, True)


@commands.command("forge.merge", title="Code Review: Merge…")
def merge(ctx: CommandContext) -> None:
    """Merge the selected / current branch's pull / merge request after an explicit
    confirmation: merge commit, squash or rebase (GitLab: merge or squash), optionally
    deleting the source branch; warns about drafts, conflicts, failing checks and missing
    approvals."""
    _forge(ctx).merge()


@commands.command("forge.add_general_comment", title="Code Review: Add Conversation Comment…")
def add_general_comment(ctx: CommandContext) -> None:
    """Comment on the selected / current branch's pull / merge request as a whole (the
    conversation, not attached to code)."""
    f = _forge(ctx)
    found = f.target()
    if found is not None:
        f.general_comment(*found)


# -- comments in the editor ----------------------------------------------------------------
@commands.command(
    "forge.add_comment", title="Code Review: Comment on Line / Selection…", is_enabled=has_view
)
def add_comment(ctx: CommandContext) -> None:
    """Comment on the caret's line, or on the selected lines (a multi-line comment), of a
    file in the current branch's pull / merge request: *Add Single Comment* publishes it,
    *Start a Review* / *Add to Review* collects it in your pending review. GitHub accepts
    only lines inside the diff (changed lines and the few around them); lines you changed
    and did not push cannot be commented on. In a pull / merge request's **diff tab**
    (*Files changed* → *diff*, also for one that is not checked out; or click a row's
    margin there): the row's own side — removed lines on the old side, added and unchanged
    ones on the new side; a range must stay within one hunk; suggested changes only on
    the new side."""
    _forge(ctx).add_comment(ctx.view)


@commands.command("forge.reply", title="Code Review: Reply to Thread…", is_enabled=has_view)
def reply(ctx: CommandContext) -> None:
    """Reply to the review thread on the caret's line (as a single comment, or into your
    pending review)."""
    f = _forge(ctx)
    item = f.item_at_caret(ctx.view)
    found = f.thread_context(ctx.view) if item is not None else None
    if item is not None and found is not None:
        f.reply(*found, item.thread)


@commands.command(
    "forge.resolve", title="Code Review: Resolve / Unresolve Thread", is_enabled=has_view
)
def resolve(ctx: CommandContext) -> None:
    """Resolve the review thread on the caret's line (or unresolve it when it is resolved —
    shown with Code Review: Show Resolved Threads)."""
    f = _forge(ctx)
    item = f.item_at_caret(ctx.view)
    found = f.thread_context(ctx.view) if item is not None else None
    if item is not None and found is not None:
        f.set_resolved(*found, item.thread, not item.thread.resolved)


@commands.command("forge.apply_suggestion", title="Code Review: Apply Suggestion", kind="text")
def apply_suggestion(ctx: CommandContext) -> None:
    """Apply the suggested change of the review thread on the caret's line to the file
    (replaces the commented lines as one undo step; asks first when the code changed since
    the suggestion was made). Review and commit it yourself. In a diff tab it opens the file
    and applies it there — only for the checked-out pull / merge request and new-side
    threads."""
    f = _forge(ctx)
    item = f.item_at_caret(ctx.view)
    if item is not None and ctx.view is not None:
        f.apply_suggestion(ctx.view, item)


@commands.command("forge.thread_actions", title="Code Review: Thread Actions…", is_enabled=has_view)
def thread_actions(ctx: CommandContext) -> None:
    """The actions of the review thread(s) on the caret's line as a menu (reply, resolve,
    apply suggestion, edit / delete your comment, open in the browser) — the same menu as
    a click on the thread's bubble in the margin."""
    f = _forge(ctx)
    view = ctx.view
    if view is None:
        return
    items = f.threads_at(view, view.GetCurrentLine())
    if not items:
        f.item_at_caret(view)  # the message
        return
    f.thread_menu(view, items)


@commands.command("forge.edit_comment", title="Code Review: Edit My Comment…", is_enabled=has_view)
def edit_comment(ctx: CommandContext) -> None:
    """Edit your (last) comment in the review thread on the caret's line."""
    f = _forge(ctx)
    item = f.item_at_caret(ctx.view)
    found = f.thread_context(ctx.view) if item is not None else None
    if item is None or found is None:
        return
    own = f.own_comments(item.thread)
    if not own:
        ctx.window.set_status_message("You have no comment in this thread")
        return
    f.edit(*found, own[-1])


@commands.command(
    "forge.delete_comment", title="Code Review: Delete My Comment…", is_enabled=has_view
)
def delete_comment(ctx: CommandContext) -> None:
    """Delete your (last) comment in the review thread on the caret's line (asks first)."""
    f = _forge(ctx)
    item = f.item_at_caret(ctx.view)
    found = f.thread_context(ctx.view) if item is not None else None
    if item is None or found is None:
        return
    own = [c for c in item.thread.comments if c.viewer_can_delete]
    if not own:
        ctx.window.set_status_message("You have no comment in this thread")
        return
    f.delete(*found, own[-1])


@commands.command("forge.next_thread", title="Code Review: Next Thread")
def next_thread(ctx: CommandContext) -> None:
    """Go to the next review thread of the current branch's pull / merge request (this
    file first, then the other files; wraps around). In a diff tab: the next thread of
    that diff."""
    _forge(ctx).next_thread(ctx.view, True)


@commands.command("forge.prev_thread", title="Code Review: Previous Thread")
def prev_thread(ctx: CommandContext) -> None:
    """Go to the previous review thread (wraps around)."""
    _forge(ctx).next_thread(ctx.view, False)


@commands.command(
    "forge.toggle_resolved_threads",
    title="Code Review: Show Resolved Threads",
    is_checked=lambda c: c.window.forge.show_resolved(),
)
def toggle_resolved_threads(ctx: CommandContext) -> None:
    """Show/hide resolved review threads in the editor (one line each) in this window; the
    default is `forge.show_resolved_threads`."""
    _forge(ctx).toggle_resolved()


# -- reviews ------------------------------------------------------------------------------
@commands.command("forge.start_review", title="Code Review: Start Review")
def start_review(ctx: CommandContext) -> None:
    """Start a pending review on the current branch's pull / merge request: new comments
    and replies are collected (visible only to you) until you submit them together
    (GitLab: your draft notes)."""
    _forge(ctx).start_review()


@commands.command("forge.submit_review", title="Code Review: Submit Review…")
def submit_review(ctx: CommandContext) -> None:
    """Publish your pending review with a verdict — Comment, Approve or Request changes —
    and an optional summary, on the pull / merge request selected in the pane (pane shown),
    else the current branch's. Without pending comments it is a review of its own (e.g. a
    plain approval). On GitLab "request changes" publishes your comments and sets your
    review state; a server too old for that only publishes the comments and says so."""
    _forge(ctx).submit_review()


@commands.command("forge.discard_review", title="Code Review: Discard Pending Review…")
def discard_review(ctx: CommandContext) -> None:
    """Delete your pending review and its unpublished comments (asks first)."""
    _forge(ctx).discard_review()


@commands.command("forge.unapprove", title="Code Review: Revoke Approval (GitLab)")
def unapprove(ctx: CommandContext) -> None:
    """Take back your approval of the selected / current branch's GitLab merge request
    (GitHub has no un-approve)."""
    _forge(ctx).unapprove()
