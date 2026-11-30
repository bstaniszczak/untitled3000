"""Helpers shared by the LSP tests (imported by conftest and the test modules)."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from untitled3000.services.lsp.events import LspEvent

FAKE_SERVER = Path(__file__).with_name("fake_server.py")


class Recorder:
    """Thread-safe sink: collects events, lets tests wait for one matching a predicate."""

    def __init__(self) -> None:
        self.events: list[LspEvent] = []
        self._cond = threading.Condition()
        self.on_event: Callable[[LspEvent], None] | None = None

    def __call__(self, ev: LspEvent) -> None:
        with self._cond:
            self.events.append(ev)
            self._cond.notify_all()
        if self.on_event is not None:
            self.on_event(ev)

    def of[E](self, kind: type[E]) -> list[E]:
        with self._cond:
            return [e for e in self.events if isinstance(e, kind)]

    def wait[E](
        self, kind: type[E], pred: Callable[[E], bool] = lambda e: True, timeout: float = 10.0
    ) -> E:
        deadline = time.monotonic() + timeout
        seen = 0
        with self._cond:
            while True:
                for e in self.events[seen:]:
                    if isinstance(e, kind) and pred(e):
                        return e
                seen = len(self.events)
                left = deadline - time.monotonic()
                if left <= 0:
                    raise AssertionError(f"no {kind.__name__} matching; got {self.events!r}")
                self._cond.wait(left)


def read_log(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    # complete lines only: the fake server may be writing one right now (a long message is
    # flushed in parts)
    lines = path.read_text(encoding="utf-8").split("\n")[:-1]
    return [json.loads(line) for line in lines if line]


def wait_until(pred: Callable[[], bool], timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while not pred():
        if time.monotonic() > deadline:
            raise AssertionError("condition not reached")
        time.sleep(0.02)
