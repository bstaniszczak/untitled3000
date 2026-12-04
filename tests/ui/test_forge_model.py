"""Pure helpers of the code review UI (ui/forge/model.py): no wx needed."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from untitled3000.services.forge import (
    ChangeRequest,
    ChecksSummary,
    Comment,
    ForgeDisabled,
    ForgeNotLoggedIn,
    ForgeToolNotFound,
    NoForgeRemote,
    Reviewer,
    ReviewThread,
    Suggestion,
    ThreadLocation,
)
from untitled3000.ui.forge import model
from untitled3000.ui.forge.model import S_CODE, S_DIM, S_HEAD

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)


def cr(**kw: object) -> ChangeRequest:
    base: dict[str, object] = {
        "provider": "github",
        "number": 12,
        "title": "Fix the parser",
        "state": "open",
        "url": "https://github.com/acme/widgets/pull/12",
    }
    base.update(kw)
    return ChangeRequest(**base)  # type: ignore[arg-type]


def thread(*bodies: str, resolved: bool = False, outdated: bool = False) -> ReviewThread:
    comments = tuple(
        Comment(str(i), "bob" if i == 0 else "alice", b, created=NOW - timedelta(hours=2))
        for i, b in enumerate(bodies)
    )
    return ReviewThread(
        "T",
        "src/app.py",
        line=3,
        original_line=3,
        resolved=resolved,
        outdated=outdated,
        comments=comments,
    )


def test_status_text() -> None:
    assert model.status_text(None, [], 0) == ""
    c = cr(review_decision="approved", checks=ChecksSummary("success"))
    t_open, t_done = thread("a"), thread("b", resolved=True)
    assert model.status_text(c, [t_open, t_done], 0) == "#12 ✓ approved · ✓ checks · 1 thread"
    c2 = cr(draft=True, review_decision="changes_requested", checks=ChecksSummary("failure"))
    assert model.status_text(c2, [t_open, t_open], 2) == (
        "#12 draft ✗ changes requested · ✗ checks · 2 threads · review: 2 pending"
    )
    assert model.status_text(cr(provider="gitlab", state="merged"), [], 0) == "!12 merged"


def test_comment_lines_and_labels() -> None:
    assert model.comment_lines((4, 2), (4, 2)) == (5, None)
    assert model.comment_lines((10, 0), (12, 0)) == (12, 11)  # ends at column 0: line 13 out
    assert model.comment_lines((12, 3), (10, 5)) == (13, 11)  # backwards selection
    assert model.comment_lines((10, 0), (11, 0)) == (11, None)
    assert model.lines_label(12, 11) == "lines 11-12" and model.lines_label(3, None) == "line 3"


def test_default_title_and_names() -> None:
    assert model.default_title("feature/frob-the_widgets", None) == "Frob the widgets"
    assert model.default_title("x", "Fix it\n\nbody") == "Fix it"
    assert model.split_message("Subject\n\nLine 1\nLine 2\n") == ("Subject", "Line 1\nLine 2")
    assert model.split_message(None) == ("", "")
    assert model.parse_names("@bob, carol  dave;acme/core") == ("bob", "carol", "dave", "acme/core")
    assert model.parse_labels("bug, needs review,") == ("bug", "needs review")


def test_body_segments() -> None:
    body = (
        "Better:\n```suggestion\nx = 1\n```\nthanks\n~~~~suggestion:-1+0\n~~~~\n```suggestion\nopen"
    )
    assert model.body_segments(body) == [
        ("text", "Better:"),
        ("suggestion", "x = 1"),
        ("text", "thanks"),
        ("suggestion", ""),
        ("text", "```suggestion\nopen"),  # unterminated: text
    ]
    assert model.first_line(body) == "Better:"
    assert model.first_line("```suggestion\nx\n```") == "(suggested change)"


def test_thread_annotation_full_compact_and_styles() -> None:
    t = thread("Please rename.\n```suggestion\nnew_name = 1\n```", "Done.")
    full = model.thread_lines(t, ThreadLocation("src/app.py", 3), now=NOW)
    texts = [x for x, _ in full]
    assert texts[0] == "● bob · 2 h ago"
    assert "   Please rename." in texts and "   │ new_name = 1" in texts
    assert "   ↳ alice · 2 h ago" in texts and "     Done." in texts
    assert dict(full)["   │ new_name = 1"] == S_CODE and full[0][1] == S_HEAD
    compact = model.thread_lines(t, None, mode="compact")
    assert compact == [("● bob: Please rename. (+1 reply) · suggestion", S_HEAD)]
    moved = model.thread_lines(t, ThreadLocation("src/app.py", 4, exact=False), now=NOW)
    assert "the commented line changed since" in moved[0][0] and moved[0][1] == S_DIM
    done = model.thread_lines(thread("x", resolved=True), None)
    assert done[0][0].startswith("✓ bob: x") and len(done) == 1
    text, styles = model.annotation([full, compact])
    assert len(styles) == len(text.encode("utf-8"))  # one style byte per UTF-8 byte
    rows = text.split("\n")
    assert len({len(r) for r in rows}) == 1  # padded to one width
    assert all(r.startswith(model.BAR) for r in rows)  # the stripe on every line
    bar = len(model.BAR.encode("utf-8"))
    assert styles[:bar] == chr(model.S_BAR) * bar
    assert "\x00" not in styles


def test_long_bodies_are_wrapped_and_capped() -> None:
    t = thread("word " * 400)
    lines = model.thread_lines(t, None)
    assert all(len(x) <= model.WRAP + 6 for x, _ in lines)
    assert "more lines in the Code Review pane" in lines[-1][0]


def test_classify_error() -> None:
    p = model.classify_error(ForgeToolNotFound("gh", "PATH"))
    assert p.status == "tool_missing" and "winget install GitHub.cli" in p.hint
    p = model.classify_error(ForgeNotLoggedIn("glab", "git.example.com", ""))
    assert p.status == "not_logged_in" and "glab auth login --hostname git.example.com" in p.hint
    assert model.classify_error(NoForgeRemote(["origin C:/x"])).status == "no_remote"
    assert model.classify_error(ForgeDisabled()).status == "disabled"
    assert model.classify_error(ValueError("boom")) == model.Problem("error", "boom")
    leaked = model.classify_error(RuntimeError("fatal: https://bob:s3cret@host.example/x.git"))
    assert "s3cret" not in leaked.message and "bob:***@host.example" in leaked.message


def test_details_html() -> None:
    c = cr(
        body="",
        reviewers=(Reviewer("bob", "approved"), Reviewer("core", "requested", team=True)),
        approvals_required=2,
        approvals_left=1,
        provider="gitlab",
        checks=ChecksSummary("failure", url="https://gitlab.com/p/-/pipelines/1"),
    )
    t = ReviewThread(
        "D1",
        "a.py",
        line=3,
        comments=(Comment("1", "bob", "x <b>", suggestions=(Suggestion("y"),)),),
    )
    own = Comment(
        "9", "alice", "mine", kind="general", viewer_can_edit=True, viewer_can_delete=True
    )
    html = model.details_html(c, [t], [own], body_html="<p>Desc</p>", colours=model.Colours())
    assert "approvals: 1 of 2" in html and "team core" in html and "Pipeline" in html
    assert 'href="u3k:thread:0:open"' in html and 'href="u3k:thread:0:resolve"' in html
    assert 'href="u3k:comment:0:edit"' in html and 'href="u3k:general"' in html
    assert "x &lt;b&gt;" in html and "<p>Desc</p>" in html
    assert "https://gitlab.com/p/-/pipelines/1" in html
    keyed = model.details_html(
        c, [t], [own], body_html="", colours=model.Colours(), nonce="k3y", files=[]
    )
    assert 'href="u3k:k3y:thread:0:resolve"' in keyed and 'href="u3k:k3y:general"' in keyed
    assert 'href="u3k:k3y:comment:0:delete"' in keyed
    assert 'href="u3k:thread' not in keyed  # every action carries the page's key


def test_action_href() -> None:
    assert model.action_href("abc", "thread:1:open") == "u3k:abc:thread:1:open"
    assert model.action_href("", "general") == "u3k:general"


@pytest.mark.parametrize(
    ("delta", "text"),
    [
        (timedelta(seconds=5), "just now"),
        (timedelta(minutes=5), "5 min ago"),
        (timedelta(days=1), "1 day ago"),
    ],
)
def test_relative_time(delta: timedelta, text: str) -> None:
    assert model.relative_time(NOW - delta, NOW) == text


def test_files_section_and_patch_text() -> None:
    from untitled3000.services.forge import ChangedFile

    files = [
        ChangedFile(
            "a.py", "modified", additions=2, deletions=1, patch="@@ -1,2 +1,3 @@\n x\n+y\n"
        ),
        ChangedFile("new.py", "renamed", old_path="old.py", patch="@@ -1 +1 @@\n-a\n+b"),
        ChangedFile("gone.py", "deleted", deletions=4, patch=None),
    ]
    t = ReviewThread("T1", "a.py", line=2, comments=(Comment("1", "bob", "hm"),))
    colours = model.Colours()
    html = model.details_html(
        cr(body=""), [t], [], body_html="", colours=colours, current=True, files=files
    )
    assert "Files changed</b> (3)" in html and "old.py → new.py" in html
    assert 'href="u3k:file:0:open"' in html and 'href="u3k:file:2:diff"' in html
    assert 'href="u3k:file:2:open"' not in html  # deleted: nothing to open
    assert "💬 1" in html
    # not checked out: diff only, with a hint
    html = model.details_html(cr(body=""), [t], [], body_html="", colours=colours, files=files)
    assert "u3k:file:0:open" not in html and "Check out the branch" in html
    loading = model.details_html(cr(body=""), [], [], body_html="", colours=colours)
    assert "loading…" in loading
    first = model.patch_text(files[0])
    assert first.startswith("diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@")
    assert "--- a/old.py\n+++ b/new.py" in model.patch_text(files[1])
    assert model.patch_text(files[1]).endswith("+b\n")
    gone = model.patch_text(files[2])
    assert "+++ /dev/null" in gone and "too large" in gone


def test_patch_range_label() -> None:
    from untitled3000.core.patch_lines import parse_patch_text

    m = parse_patch_text("--- a/x\n+++ b/x\n@@ -1,3 +1,3 @@\n a\n-b\n+B\n c\n")
    assert model.patch_range_label(m.selection(4, 4)) == "old line 2 (removed)"
    assert model.patch_range_label(m.selection(5, 5)) == "new line 2 (added)"
    assert model.patch_range_label(m.selection(3, 3)) == "new line 1 (unchanged)"
    assert model.patch_range_label(m.selection(5, 6)) == "new lines 2-3"
    assert model.patch_range_label(m.selection(4, 5)) == "old line 2 to new line 2"


def test_list_note() -> None:
    note = model.list_note
    assert note("gitlab", "assigned", loading=True, shown=0) == "Loading…"
    assert note("gitlab", "assigned", loading=True, shown=3) == "Updating…"
    assert note("gitlab", "assigned", loading=False, shown=3) == ""
    assert note("gitlab", "assigned", loading=False, shown=0) == (
        "No merge requests match “Assigned to me”."
    )
    assert note("github", "waiting", loading=False, shown=0) == (
        "No pull requests of this repository are waiting for your review."
    )
    failed = note("gitlab", "assigned", loading=False, shown=1, error="HTTP 500")
    assert failed == "Could not load “Assigned to me”: HTTP 500"
    assert model.filter_label("review_requested") == "Review requested"


def test_a_shortcut_filter_is_not_saved_for_the_project() -> None:
    assert model.filter_to_save("open", "waiting", shortcut=True) == "open"
    assert model.filter_to_save("open", "mine", shortcut=False) == "mine"


def test_parse_filter_takes_only_known_filters() -> None:
    assert model.parse_filter("waiting") == "waiting"
    assert model.parse_filter("merged") == "merged"
    for junk in (None, "", "nope", 3, ["waiting"], {"a": 1}):
        assert model.parse_filter(junk) == "open"


# ------------------------------------------------------------------ loading state (spinner)


def test_load_tracker_follows_the_latest_click() -> None:
    t = model.LoadTracker()
    a = t.start_details(7)
    assert t.details_number == 7 and t.busy
    b = t.start_details(8)  # clicked another row meanwhile
    assert t.details_number == 8
    assert t.finish_details(a) is False  # A's late completion: B's spinner stays
    assert t.details_number == 8
    assert t.finish_details(b) is True
    assert t.details_number is None and not t.busy
    assert t.finish_details(b) is False  # twice is harmless


def test_load_tracker_failure_clears_like_completion() -> None:
    t = model.LoadTracker()
    tok = t.start_details(3)
    assert t.finish_details(tok)
    assert t.details_number is None


def test_load_tracker_list_superseded_by_a_newer_filter() -> None:
    t = model.LoadTracker()
    a = t.start_list("open")
    b = t.start_list("closed")
    assert t.list_filter == "closed"
    assert t.finish_list(a) is False and t.list_filter == "closed"
    assert t.finish_list(b) is True and t.list_filter is None


def test_load_tracker_lists_and_details_are_independent() -> None:
    t = model.LoadTracker()
    lt = t.start_list("open")
    dt = t.start_details(1)
    assert t.finish_list(lt) and t.details_number == 1
    assert t.finish_details(dt) and not t.busy


def test_load_tracker_clear_ignores_everything_in_flight() -> None:
    t = model.LoadTracker()
    lt, dt = t.start_list("open"), t.start_details(1)
    t.clear()
    assert not t.busy
    assert not t.finish_list(lt) and not t.finish_details(dt)
    new = t.start_details(2)  # a new repository's load is not cleared by the old ones
    assert not t.finish_details(dt) and t.details_number == 2
    assert t.finish_details(new)


def test_spinner_text_cycles() -> None:
    n = len(model.SPINNER_FRAMES)
    assert model.spinner_text(0, "#7") == f"{model.SPINNER_FRAMES[0]} #7"
    assert model.spinner_text(n, "#7") == model.spinner_text(0, "#7")
