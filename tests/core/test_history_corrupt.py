"""The state machine behind the damaged-project-history question."""

from __future__ import annotations

from untitled3000.core.history_corrupt import CorruptState, CorruptStores


def test_found_once_then_asked_then_replace() -> None:
    c = CorruptStores()
    assert c.state("k") is None and not c.blocked("k")
    assert c.found("k") is True
    assert c.found("k") is False  # once per project and session
    assert c.state("k") is CorruptState.PENDING and c.blocked("k")
    c.asked("k")
    assert c.state("k") is CorruptState.ASKED and c.blocked("k")
    assert c.decide("k", replace=True)
    assert c.state("k") is CorruptState.REPLACE and not c.blocked("k")
    assert not c.decide("k", replace=False)  # decided already
    assert c.found("k") is False  # not asked again


def test_keep_stays_blocked() -> None:
    c = CorruptStores()
    c.found("k")
    assert c.decide("k", replace=False)
    assert c.state("k") is CorruptState.KEEP and c.blocked("k")
    assert c.found("k") is False


def test_projects_are_independent_and_unknown_cannot_be_decided() -> None:
    c = CorruptStores()
    assert not c.decide("x", replace=True)
    c.found("a")
    assert not c.blocked("b") and c.found("b")


def test_give_up_keeps_the_data_folder() -> None:
    c = CorruptStores()
    c.found("k")
    c.decide("k", replace=True)
    c.give_up("k")
    assert c.state("k") is CorruptState.KEEP and c.blocked("k")
