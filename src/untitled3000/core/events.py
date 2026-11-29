"""Typed event bus.

Events are plain (frozen) dataclasses; handlers subscribe by event type (subclasses are
delivered to handlers of their base classes). Handler exceptions are caught and reported,
never propagated to the emitter. Optional per-subscription debounce uses a scheduler
(``Dispatcher.call_later``), so it works on the GUI thread without importing wx.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from untitled3000.core.async_bridge import Cancellable
from untitled3000.core.disposable import Disposable

log = logging.getLogger(__name__)


class Scheduler(Protocol):
    def call_later(self, delay: float, fn: Callable[[], None]) -> Cancellable: ...


ErrorReporter = Callable[[str, BaseException], None]


@dataclass(eq=False)
class _Sub:
    event_type: type
    handler: Callable[[Any], None]
    owner: str
    debounce: float | None
    pending: Cancellable | None = None
    last_event: Any = None


class EventBus:
    def __init__(
        self, scheduler: Scheduler | None = None, on_error: ErrorReporter | None = None
    ) -> None:
        self._subs: list[_Sub] = []
        self._scheduler = scheduler
        self._on_error = on_error

    def on[E](
        self,
        event_type: type[E],
        handler: Callable[[E], None],
        *,
        owner: str = "core",
        debounce: float | None = None,
    ) -> Disposable:
        if debounce is not None and self._scheduler is None:
            raise ValueError("debounce requires a scheduler")
        sub = _Sub(event_type, handler, owner, debounce)
        self._subs.append(sub)

        def remove() -> None:
            if sub.pending is not None:
                sub.pending.cancel()
            if sub in self._subs:
                self._subs.remove(sub)

        return Disposable(remove)

    def emit(self, event: object) -> None:
        for sub in list(self._subs):
            if not isinstance(event, sub.event_type):
                continue
            if sub.debounce is None:
                self._call(sub, event)
            else:
                self._debounced(sub, event)

    def _debounced(self, sub: _Sub, event: object) -> None:
        assert self._scheduler is not None
        sub.last_event = event
        if sub.pending is not None:
            sub.pending.cancel()

        def fire() -> None:
            sub.pending = None
            if sub in self._subs:
                ev, sub.last_event = sub.last_event, None
                self._call(sub, ev)

        sub.pending = self._scheduler.call_later(sub.debounce or 0.0, fire)

    def _call(self, sub: _Sub, event: object) -> None:
        try:
            sub.handler(event)
        except Exception as e:
            log.exception(
                "event handler failed (owner=%s, event=%s)", sub.owner, type(event).__name__
            )
            if self._on_error is not None:
                try:
                    self._on_error(sub.owner, e)
                except Exception:
                    log.exception("error reporter failed")


# -- core editor events ------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class BufferOpened:
    buffer_id: int
    path: str | None


@dataclass(frozen=True, slots=True)
class BufferSaved:
    buffer_id: int
    path: str


@dataclass(frozen=True, slots=True)
class BufferClosed:
    buffer_id: int
    path: str | None


@dataclass(frozen=True, slots=True)
class BufferModified:
    buffer_id: int


@dataclass(frozen=True, slots=True)
class DirtyChanged:
    buffer_id: int
    dirty: bool


@dataclass(frozen=True, slots=True)
class SelectionChanged:
    buffer_id: int


@dataclass(frozen=True, slots=True)
class ActiveViewChanged:
    buffer_id: int | None


@dataclass(frozen=True, slots=True)
class SettingsChanged:
    keys: frozenset[str]


@dataclass(frozen=True, slots=True)
class WindowClosing:
    pass


@dataclass(frozen=True, slots=True)
class ProjectConfigChanged:
    """A project's ``.untitled/project.json`` was saved in the editor, created, changed on
    disk or deleted (``root``: the project folder). Features that read their own section
    (``"docker"``, ``"terminal"`` …) read it again."""

    root: Path
