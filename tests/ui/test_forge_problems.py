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
