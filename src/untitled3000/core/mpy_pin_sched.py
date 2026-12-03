"""When to run the pin analysis and whether its result still counts (pure, wx-free).

The UI (``ui/micropython/pins.py``) polls the active view's change counter; this module holds
the rules, so they are testable without a window.

* :class:`RunKey` - what an analysis was made for: the buffer, its text version (change
  counter), the resolved board id and the settings generation. Two equal keys give the same
  result, so a run is needed only when the key moved (:func:`needs_run`) and a result is
  applied only while its key is still the current one (:func:`is_current`).
* :class:`Settle` - the typing debounce: fed the text version on every tick, it says when the
  version has been the same for ``ticks`` consecutive ticks.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class RunKey:
    buffer: int
    counter: int  # the document's change counter
    board: str  # resolved board id
    generation: int = 0  # bumped when the settings that matter changed


def needs_run(done: RunKey | None, current: RunKey) -> bool:
    """A run is needed unless the last one (started or finished) was for ``current``."""
    return done != current


def is_current(started: RunKey, current: RunKey) -> bool:
    """The result of a run made for ``started`` may be shown."""
    return started == current


class Settle:
    """True once the same value was fed ``ticks`` times in a row (a quiet period)."""

    def __init__(self, ticks: int = 2) -> None:
        self.ticks = ticks
        self._value: object = None
        self._count = 0

    def feed(self, value: object) -> bool:
        if value == self._value:
            self._count += 1
        else:
            self._value = value
            self._count = 1
        return self._count >= self.ticks

    def reset(self) -> None:
        self._value = None
        self._count = 0
