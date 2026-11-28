"""Helpers for the MicroPython service tests (async runner, event recorder)."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable, Coroutine
from typing import Any

from untitled3000.services.micropython import DeviceSession, MpyEvent, OutputEvent
from untitled3000.services.micropython.fake import FakeBoard


def run[T](coro: Coroutine[Any, Any, T], timeout: float = 30.0) -> T:
    async def bounded() -> T:
        return await asyncio.wait_for(coro, timeout)

    return asyncio.run(bounded())


class Recorder:
    """Event sink: keeps every event (called on the loop thread)."""

    def __init__(self) -> None:
        self.events: list[MpyEvent] = []
        self.threads: set[int] = set()

    def __call__(self, ev: MpyEvent) -> None:
        self.threads.add(threading.get_ident())
        self.events.append(ev)

    def of[E](self, kind: type[E]) -> list[E]:
        return [e for e in self.events if isinstance(e, kind)]

    def text(self, stream: str | None = None) -> str:
        return "".join(e.text for e in self.of(OutputEvent) if stream is None or e.stream == stream)

    async def wait_for(self, pred: Callable[[], bool], timeout: float = 5.0) -> None:
        loop = asyncio.get_running_loop()
        end = loop.time() + timeout
        while not pred():
            if loop.time() > end:
                raise AssertionError(f"condition not met; repl text so far: {self.text()!r}")
            await asyncio.sleep(0.01)


def make_session(board: FakeBoard, rec: Recorder | None = None, **kw: Any) -> DeviceSession:
    return DeviceSession("fake:test", sink=rec, link_factory=board.open, **kw)
