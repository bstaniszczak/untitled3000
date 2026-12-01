"""The Plugins log: what plugins wrote (``ctx.log``) and what went wrong with them.

Kept in memory (the newest :data:`MAX_ENTRIES`), mirrored to the editor's log file under
the logger ``untitled3000.plugins.<name>``; shown by ``Plugins: Show Log`` in a read-only
tab that follows new entries while it is open.
"""

from __future__ import annotations

import logging
import threading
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
    """``write`` may be called from any thread (``ctx.log`` in a worker thread); the
    listeners (the Plugins log tab: a Scintilla control) are called on the GUI thread —
    through ``post`` (the dispatcher's) when the writer is another thread."""

    def __init__(self, post: Callable[[Callable[[], None]], None] | None = None) -> None:
        self.entries: deque[LogEntry] = deque(maxlen=MAX_ENTRIES)
        self.listeners: list[Callable[[LogEntry], None]] = []
        # called once per batch (a list of entries) - cheaper for a Scintilla tab than
        # one call per line when a plugin or its stderr floods the log
        self.batch_listeners: list[Callable[[list[LogEntry]], None]] = []
        self.post = post
        self._lock = threading.Lock()
        self._pending: list[LogEntry] = []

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
        if self.post is not None and threading.current_thread() is not threading.main_thread():
            # one GUI call per batch: entries written meanwhile join the pending list
            with self._lock:
                first = not self._pending
                self._pending.append(entry)
            if first:
                self.post(self._flush)
        else:
            self._tell([entry])
        return entry

    def _flush(self) -> None:
        with self._lock:
            batch, self._pending = self._pending, []
        if batch:
            self._tell(batch)

    def _tell(self, batch: list[LogEntry]) -> None:
        for fn in list(self.listeners):
            for entry in batch:
                try:
                    fn(entry)
                except Exception:
                    logging.getLogger(__name__).exception("plugin log listener failed")
        for bfn in list(self.batch_listeners):
            try:
                bfn(batch)
            except Exception:
                logging.getLogger(__name__).exception("plugin log listener failed")

    def text(self) -> str:
        return "\n".join(e.format() for e in self.entries) + ("\n" if self.entries else "")

    def for_plugin(self, plugin: str) -> list[LogEntry]:
        return [e for e in self.entries if e.plugin == plugin]
