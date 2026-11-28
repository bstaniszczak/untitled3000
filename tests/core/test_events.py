from __future__ import annotations

from dataclasses import dataclass

import pytest

from untitled3000.core.async_bridge import ManualDispatcher
from untitled3000.core.events import BufferSaved, EventBus


@dataclass(frozen=True)
class Base:
    n: int


@dataclass(frozen=True)
class Child(Base):
    pass


def test_dispatch_by_type_and_subclass() -> None:
    bus = EventBus()
    base, child = [], []
    bus.on(Base, base.append)
    bus.on(Child, child.append)
    bus.emit(Base(1))
    bus.emit(Child(2))
    assert [e.n for e in base] == [1, 2]
    assert [e.n for e in child] == [2]


def test_dispose_unsubscribes() -> None:
    bus = EventBus()
    seen = []
    h = bus.on(Base, seen.append)
    h.dispose()
    bus.emit(Base(1))
    assert seen == []


def test_handler_errors_are_isolated_and_reported() -> None:
    reported = []
    bus = EventBus(on_error=lambda owner, e: reported.append((owner, str(e))))
    seen = []

    def bad(_: Base) -> None:
        raise RuntimeError("boom")

    bus.on(Base, bad, owner="plugin.x")
    bus.on(Base, seen.append)
    bus.emit(Base(1))
    assert len(seen) == 1
    assert reported == [("plugin.x", "boom")]


def test_debounce_delivers_last_event_once() -> None:
    d = ManualDispatcher()
    bus = EventBus(scheduler=d)
    seen = []
    bus.on(Base, seen.append, debounce=0.1)
    for i in range(5):
        bus.emit(Base(i))
        d.advance(0.05)
    assert seen == []
    d.advance(0.1)
    assert [e.n for e in seen] == [4]


def test_debounce_cancelled_on_dispose() -> None:
    d = ManualDispatcher()
    bus = EventBus(scheduler=d)
    seen = []
    h = bus.on(Base, seen.append, debounce=0.1)
    bus.emit(Base(1))
    h.dispose()
    d.advance(1)
    assert seen == []


def test_debounce_requires_scheduler() -> None:
    with pytest.raises(ValueError):
        EventBus().on(Base, print, debounce=0.1)


def test_core_event_types_are_hashable_frozen() -> None:
    e = BufferSaved(1, "x.py")
    assert hash(e) == hash(BufferSaved(1, "x.py"))
