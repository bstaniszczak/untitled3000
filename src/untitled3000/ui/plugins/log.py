"""The Plugins log: what plugins wrote (``ctx.log``) and what went wrong with them.

Kept in memory (the newest :data:`MAX_ENTRIES`), mirrored to the editor's log file under
the logger ``untitled3000.plugins.<name>``; shown by ``Plugins: Show Log`` in a read-only
tab that follows new entries while it is open.
"""

from __future__ import annotations

import logging
import time
import traceback
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass

MAX_ENTRIES = 2000
_LEVELS = {"debug": logging.DEBUG, "info": logging.INFO, "warning": logging.WARNING}


@dataclass(frozen=True, slots=True)
class LogEntry:
    time: float
    plugin: str
    level: str  # debug | info | warning | error
    message: str

    def format(self) -> str:
        stamp = time.strftime("%H:%M:%S", time.localtime(self.time))
        return f"{stamp} [{self.level.upper():7}] {self.plugin}: {self.message}"


class PluginLog:
    def __init__(self) -> None:
        self.entries: deque[LogEntry] = deque(maxlen=MAX_ENTRIES)
        self.listeners: list[Callable[[LogEntry], None]] = []

    def write(
        self, plugin: str, level: str, message: str, exc: BaseException | None = None
    ) -> LogEntry:
        if exc is not None:
            tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)).rstrip()
            message = f"{message}\n{tb}"
        entry = LogEntry(time.time(), plugin, level, message)
        self.entries.append(entry)
        logging.getLogger(f"untitled3000.plugins.{plugin}").log(
            _LEVELS.get(level, logging.ERROR), "%s", message
        )
        for fn in list(self.listeners):
            try:
                fn(entry)
            except Exception:
                logging.getLogger(__name__).exception("plugin log listener failed")
        return entry

    def text(self) -> str:
        return "\n".join(e.format() for e in self.entries) + ("\n" if self.entries else "")

    def for_plugin(self, plugin: str) -> list[LogEntry]:
        return [e for e in self.entries if e.plugin == plugin]
