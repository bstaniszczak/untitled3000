"""The *Waiting for my review* list is the review inbox's answer: before the inbox has one
(a first poll of a project inside WSL takes many seconds) the pane must say it is loading,
never "nothing is waiting"; a failed poll of the repository's host is shown as an error."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from untitled3000.services.forge.reviews import InboxSnapshot, SourceStatus
from untitled3000.ui.forge import model
from untitled3000.ui.forge.pane import ReviewPane


def _pane(snapshot: InboxSnapshot | None) -> Any:
    return SimpleNamespace(bridge=SimpleNamespace(inbox=SimpleNamespace(snapshot=snapshot)))


def _fs(host: str = "gitlab.com") -> Any:
    return SimpleNamespace(repo=SimpleNamespace(ref=SimpleNamespace(host=host)))


def test_no_answer_yet_is_loading() -> None:
    loading, error = ReviewPane._inbox_state(_pane(None), _fs())
    assert (loading, error) == (True, None)
    assert model.list_note("gitlab", "waiting", loading=True, shown=0) == "Loading…"


def test_a_failed_poll_of_this_host_is_an_error() -> None:
    src = SourceStatus("glab", "gitlab.com", None, "Ubuntu-22.04", ok=False, error="glab: 401")
    loading, error = ReviewPane._inbox_state(_pane(InboxSnapshot(sources=(src,))), _fs())
    assert (loading, error) == (False, "glab: 401")
    other = SourceStatus("gh", "github.com", "me", "", ok=False, error="offline")
    assert ReviewPane._inbox_state(_pane(InboxSnapshot(sources=(other,))), _fs()) == (False, None)


def test_a_quiet_hint_when_nothing_is_polled() -> None:
    snap = InboxSnapshot(hint="glab is not logged in")
    assert ReviewPane._inbox_state(_pane(snap), _fs()) == (False, "glab is not logged in")


def test_an_answer_with_nothing_waiting_says_so() -> None:
    src = SourceStatus("glab", "gitlab.com", "me", "Ubuntu-22.04", ok=True)
    assert ReviewPane._inbox_state(_pane(InboxSnapshot(sources=(src,))), _fs()) == (False, None)
    note = model.list_note("gitlab", "waiting", loading=False, shown=0)
    assert "waiting for your review" in note
