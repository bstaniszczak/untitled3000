"""What happens to a damaged ``index.db`` in a project's own history folder (wx-free).

The data-folder store is the user's own: a damaged index is moved aside and a new one
starts, silently. The store inside a project folder may be someone else's data (or a file
the user wants to repair), so it is **never touched on its own**: the first time it is found
damaged the project is ``PENDING`` — its versions go to the data folder, nothing is lost,
saving never waits — and the user is asked once per editor session (``ASKED``). The answer
is ``REPLACE`` (the damaged file is moved aside, a new store starts, the project store is
used again) or ``KEEP`` (the data folder for the rest of the session, no byte of the
project's history folder is written or read). The next session asks again: nothing is
persisted.

This class only holds the states (thread-safe, never blocks); the dialog is the GUI's.
"""

from __future__ import annotations

import enum
import threading


class CorruptState(enum.Enum):
    PENDING = "pending"  # found damaged, the question is not shown yet
    ASKED = "asked"  # the question is open
    REPLACE = "replace"  # the user said replace: the store is being / was replaced
    KEEP = "keep"  # the user said keep: stay on the data folder this session


class CorruptStores:
    """The per-project state machine, keyed by the project's store id."""

    def __init__(self) -> None:
        self._states: dict[str, CorruptState] = {}
        self._lock = threading.Lock()

    def state(self, key: str) -> CorruptState | None:
        with self._lock:
            return self._states.get(key)

    def found(self, key: str) -> bool:
        """The store of ``key`` was found damaged. True only the first time in this
        session: the caller asks the user then (once per project and session)."""
        with self._lock:
            if key in self._states:
                return False
            self._states[key] = CorruptState.PENDING
            return True

    def asked(self, key: str) -> None:
        """The question is on screen now."""
        with self._lock:
            if self._states.get(key) is CorruptState.PENDING:
                self._states[key] = CorruptState.ASKED

    def decide(self, key: str, *, replace: bool) -> bool:
        """The user's answer. False when there is nothing to decide (not found, or already
        decided)."""
        with self._lock:
            if self._states.get(key) not in (CorruptState.PENDING, CorruptState.ASKED):
                return False
            self._states[key] = CorruptState.REPLACE if replace else CorruptState.KEEP
            return True

    def blocked(self, key: str) -> bool:
        """The project's store must not be used or even opened now: damaged and not
        (yet) replaced."""
        with self._lock:
            s = self._states.get(key)
            return s is not None and s is not CorruptState.REPLACE

    def give_up(self, key: str) -> None:
        """A replace failed (the file could not be moved): stay on the data folder."""
        with self._lock:
            self._states[key] = CorruptState.KEEP
