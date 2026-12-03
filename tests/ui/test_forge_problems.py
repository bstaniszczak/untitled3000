"""ui/forge/problems.py: the log kept in step with the Problems pane's store (no wx)."""

from __future__ import annotations

from untitled3000.core import review_problems as rp
from untitled3000.services.forge import ChangeRequest
from untitled3000.ui.forge.model import Problem
from untitled3000.ui.forge.problems import ReviewProblems


def _cr(n: int = 330) -> ChangeRequest:
    return ChangeRequest(provider="gitlab", number=n, title="Fix it", state="open", url="")


def _texts(rps: ReviewProblems) -> list[str]:
    return [r.message for r in rps.store.problems()]


def test_failure_appears_and_success_removes_it() -> None:
    rps = ReviewProblems()
    rps.operation_failed("r", "Approving…", Problem("error", "refused", "log in"), _cr())
    (row,) = rps.store.problems()
    assert row.uri.startswith(rp.SCHEME) and row.source == "Code Review"
    assert "!330 Fix it" in row.message and "refused" in row.message and "log in" in row.message
    assert rps.entry_for_uri(row.uri) is not None
    rps.operation_ok("r", "Approving…", _cr())
    assert _texts(rps) == []


def test_background_failure_is_one_row_until_the_next_good_load() -> None:
    rps = ReviewProblems()
    for _ in range(5):
        rps.load_failed("r", "offline")
    assert len(_texts(rps)) == 1
    rps.load_ok("r")
    assert _texts(rps) == []


def test_user_refresh_clears_operations_too() -> None:
    rps = ReviewProblems()
    rps.operation_failed("r", "Merging…", Problem("error", "x"), _cr())
    rps.load_ok("r")  # an automatic reload does not clear it
    assert len(_texts(rps)) == 1
    rps.load_ok("r", user_refresh=True)
    assert _texts(rps) == []


def test_status_text_points_to_problems() -> None:
    assert ReviewProblems.status_text("Merge request: boom").endswith("(see Problems)")


def test_entries_are_listed_only_by_windows_showing_the_repository_and_leave_with_it() -> None:
    rps = ReviewProblems()
    win_a, win_b = rps.window_store(1), rps.window_store(2)
    rps.follow(1, "a")
    rps.follow(2, "b")
    rps.operation_failed("a", "Approving…", Problem("error", "refused"), _cr())
    rps.load_failed("b", "offline")
    assert [r.message for r in win_a.problems()] == ["!330 Fix it: Approving failed: refused"]
    assert len(win_b.problems()) == 1 and "offline" in win_b.problems()[0].message
    rps.follow(1, "b")  # the window left a: nobody shows it, its entries go
    assert win_a.problems()[0].message.endswith("offline") and len(win_a.problems()) == 1
    assert len(rps.store.problems()) == 1
    rps.release(2)  # b is still shown by window 1
    assert len(rps.store.problems()) == 1
    rps.release(1)
    assert rps.store.problems() == []
