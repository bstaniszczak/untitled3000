"""Code Review problems: what an error becomes, when entries leave, the cap."""

from __future__ import annotations

from untitled3000.core import review_problems as rp
from untitled3000.core.review_problems import ReviewProblemLog


def _op(
    log: ReviewProblemLog, what: str = "Approving…", number: int = 330, repo: str = "r"
) -> None:
    log.add_operation(repo, what, "boom", "try x", number=number, ref=f"!{number}", title="T")


def test_operation_entry_text() -> None:
    log = ReviewProblemLog()
    _op(log)
    (e,) = log.entries()
    assert e.what == "Approving"
    assert rp.text_for(e) == "!330 T: Approving failed: boom — try x"
    d = rp.diagnostic_for(e)
    assert d.source == "Code Review" and d.severity == rp.Severity.ERROR
    assert rp.id_of(rp.uri_for(e)) == e.id
    assert rp.id_of("file:///x") is None


def test_same_operation_on_same_request_is_replaced_not_duplicated() -> None:
    log = ReviewProblemLog()
    _op(log)
    _op(log)
    _op(log, number=331)
    assert len(log) == 2


def test_success_clears_only_the_same_kind_and_request() -> None:
    log = ReviewProblemLog()
    _op(log)
    _op(log, "Merging…")
    _op(log, number=331)
    assert log.clear_operation("r", "Approving…", 330)
    assert {(e.what, e.number) for e in log.entries()} == {("Merging", 330), ("Approving", 331)}
    assert not log.clear_operation("r", "Approving…", 330)


def test_refresh_clears_operations_but_not_the_load_entry() -> None:
    log = ReviewProblemLog()
    _op(log)
    _op(log, repo="other")
    log.set_load_failure("r", "offline")
    assert log.clear_operations("r")
    kinds = {(e.repo, e.kind) for e in log.entries()}
    assert kinds == {("other", "operation"), ("r", "load")}


def test_load_failure_is_one_entry_replaced_in_place() -> None:
    log = ReviewProblemLog()
    first = log.set_load_failure("r", "offline")
    _op(log)
    again = log.set_load_failure("r", "still offline", "check network")
    assert again.id == first.id and len(log) == 2
    assert log.entries()[0].message == "still offline"
    assert rp.diagnostic_for(again).severity == rp.Severity.WARNING
    assert log.clear_load("r") and len(log) == 1
    assert not log.clear_load("r")


def test_cap_drops_the_oldest() -> None:
    log = ReviewProblemLog(max_entries=3)
    for n in range(1, 6):
        _op(log, number=n)
    assert [e.number for e in log.entries()] == [3, 4, 5]


def test_default_cap_is_50() -> None:
    log = ReviewProblemLog()
    for n in range(80):
        _op(log, number=n)
    assert len(log) == 50 and log.entries()[0].number == 30


def test_status_pointer_and_uri_order() -> None:
    assert rp.short_pointer("x").endswith("(see Problems)")
    assert rp.uri_of_id(2) < rp.uri_of_id(10)


def test_repo_viewers_release_a_repository_only_with_its_last_viewer() -> None:
    v = rp.RepoViewers()
    assert v.set(1, "a") == [] and v.set(2, "a") == []
    assert v.set(1, "b") == []  # window 2 still shows a
    assert v.drop(2) == ["a"]
    assert v.set(1, None) == ["b"]
    assert v.drop(1) == [] and v.drop(1) == []


def test_repo_viewers_visibility_is_per_window() -> None:
    v = rp.RepoViewers()
    v.set(1, "a")
    v.set(2, "b")
    assert v.shows(1, "a") and not v.shows(1, "b") and v.shows(2, "b")
    assert not v.shows(3, "a") and not v.shows(1, "")
