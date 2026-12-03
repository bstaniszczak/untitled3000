"""Shared types of the flashing service."""

from __future__ import annotations

import asyncio
import contextlib
import threading
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Literal

from untitled3000.core.mpy_flash import Phase

type Status = Literal["ok", "cancelled", "failed"]


@dataclass(frozen=True, slots=True)
class FlashProgress:
    """What the progress callback gets (always on the AsyncRuntime loop thread — wrap it with the
    dispatcher to reach the GUI thread).

    ``percent`` is None while the phase has no measure; ``step`` / ``steps``: which esptool
    run (erase, then write) of how many."""

    phase: Phase
    percent: float | None = None
    text: str = ""
    step: int = 1
    steps: int = 1


@dataclass(frozen=True, slots=True)
class FlashResult:
    """The outcome of a flash. ``message`` is short and readable (for a dialog / the status
    bar), ``log`` the raw tail of esptool's output (for a log pane), ``warnings`` the
    firmware file's warnings."""

    status: Status
    message: str = ""
    log: str = ""
    warnings: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return self.status == "ok"


type ProgressCallback = Callable[[FlashProgress], None]
#: The seam to the device session: ``before`` closes it (the port must be free), ``after``
#: reopens it — called even when the flash failed or was cancelled.
type SessionHook = Callable[[], Awaitable[None]]


class FlashCancel:
    """A cancel token usable from any thread. ``cancel()`` once; both flashers poll it
    (esptool: awaited on the loop; UF2: between chunks)."""

    def __init__(self) -> None:
        self._flag = threading.Event()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._event: asyncio.Event | None = None

    @property
    def cancelled(self) -> bool:
        return self._flag.is_set()

    def cancel(self) -> None:
        self._flag.set()
        if self._loop is not None and self._event is not None:
            with contextlib.suppress(RuntimeError):  # the loop is closed: nobody is waiting
                self._loop.call_soon_threadsafe(self._event.set)

    async def wait(self) -> None:
        """Return when cancelled (must be awaited on one loop)."""
        self._loop = asyncio.get_running_loop()
        self._event = asyncio.Event()
        if self._flag.is_set():
            self._event.set()
        await self._event.wait()
