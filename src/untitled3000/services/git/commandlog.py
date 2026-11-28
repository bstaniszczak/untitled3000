"""Command log: every git command the service runs, for "Show Git command" (planned).

The forge service (``services/forge``) can record its ``gh`` / ``glab`` calls in the same
log: such records carry ``display`` (the command as typed, e.g. ``("gh", "api", …)``).
Commands run inside a WSL distribution carry ``wsl = (distro, linux_cwd)``; their
``command_line`` is the ``wsl.exe -d <distro> --cd <dir> git …`` a user could type.

A bounded ring buffer of :class:`CommandRecord` (immutable). A record is published twice:
when the command starts (``state == "running"``) and when it ends (same ``id``, final
state). Subscribers are called **on the AsyncRuntime loop thread** with the record; the UI
wraps them with ``dispatcher.post``. :meth:`CommandLog.entries` is a thread-safe snapshot.
"""

from __future__ import annotations

import logging
import shlex
import threading
import time
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import Literal

from untitled3000.core.disposable import Disposable

log = logging.getLogger(__name__)

type CommandState = Literal["running", "ok", "failed", "cancelled", "timeout"]

# Options the runner puts in front of every command (hidden in the display form).
BASE_ARGS: tuple[str, ...] = (
    "--no-pager",
    "-c",
    "core.quotepath=false",
    "-c",
    "color.ui=false",
    "-c",
    "i18n.logOutputEncoding=UTF-8",
)

STDERR_TAIL = 2000  # characters of stderr kept per record


def display_args(argv: Sequence[str]) -> list[str]:
    """``argv`` as a user would type it: ``git`` instead of the full executable path and
    without the options the runner always adds (:data:`BASE_ARGS`)."""
    args = list(argv[1:])
    if args[: len(BASE_ARGS)] == list(BASE_ARGS):
        args = args[len(BASE_ARGS) :]
    return ["git", *args]


def format_command(argv: Sequence[str]) -> str:
    """One shell line for the command (POSIX quoting; also valid in PowerShell for paths
    without single quotes)."""
    return shlex.join(display_args(argv))


@dataclass(frozen=True, slots=True)
class CommandRecord:
    id: int
    argv: tuple[str, ...]  # the real argv (full executable path, -c options …)
    cwd: str
    started: float  # time.time() at start
    write: bool  # the command may change the repository (False = read-only, no locks)
    state: CommandState = "running"
    duration: float | None = None  # seconds, None while running
    returncode: int | None = None
    stderr_tail: str = ""
    stdin_size: int = 0  # bytes sent on stdin (patch, commit message, blame contents)
    display: tuple[str, ...] | None = None  # argv as typed ("gh", "api", …), set for non-git
    # tools and for commands run inside WSL ("git", "status", …)
    wsl: tuple[str, str] | None = None  # (distro, Linux cwd) of a command run inside WSL

    @property
    def command_line(self) -> str:
        """The command as a user would type it (``git status --porcelain=v2 …``; inside WSL
        ``wsl.exe -d Ubuntu --cd /home/me/p git status …``)."""
        shown = list(self.display) if self.display is not None else display_args(self.argv)
        if self.wsl is not None:
            return shlex.join(("wsl.exe", "-d", self.wsl[0], "--cd", self.wsl[1], *shown))
        return shlex.join(shown)

    @property
    def tool(self) -> str:
        """``"git"``, ``"gh"``, ``"glab"`` …"""
        return self.display[0] if self.display else "git"


type Subscriber = Callable[[CommandRecord], None]


class CommandLog:
    def __init__(self, maxlen: int = 200) -> None:
        self._lock = threading.Lock()
        self._records: deque[CommandRecord] = deque(maxlen=max(1, maxlen))
        self._subscribers: list[Subscriber] = []
        self._next_id = 1

    @property
    def maxlen(self) -> int:
        return self._records.maxlen or 0

    def entries(self) -> list[CommandRecord]:
        """Oldest first (thread-safe snapshot)."""
        with self._lock:
            return list(self._records)

    def subscribe(self, fn: Subscriber) -> Disposable:
        with self._lock:
            self._subscribers.append(fn)

        def remove() -> None:
            with self._lock:
                if fn in self._subscribers:
                    self._subscribers.remove(fn)

        return Disposable(remove)

    def clear(self) -> None:
        with self._lock:
            self._records.clear()

    def start(
        self,
        argv: Sequence[str],
        cwd: str,
        *,
        write: bool,
        stdin_size: int = 0,
        display: Sequence[str] | None = None,
        wsl: tuple[str, str] | None = None,
    ) -> CommandRecord:
        with self._lock:
            rec = CommandRecord(
                id=self._next_id,
                argv=tuple(argv),
                cwd=cwd,
                started=time.time(),
                write=write,
                stdin_size=stdin_size,
                display=tuple(display) if display is not None else None,
                wsl=wsl,
            )
            self._next_id += 1
            self._records.append(rec)
        self._notify(rec)
        return rec

    def finish(
        self,
        rec: CommandRecord,
        state: CommandState,
        *,
        duration: float,
        returncode: int | None = None,
        stderr: str = "",
    ) -> CommandRecord:
        tail = stderr[-STDERR_TAIL:] if len(stderr) > STDERR_TAIL else stderr
        done = replace(rec, state=state, duration=duration, returncode=returncode, stderr_tail=tail)
        with self._lock:
            for i in range(len(self._records) - 1, -1, -1):
                if self._records[i].id == rec.id:
                    self._records[i] = done
                    break
        self._notify(done)
        return done

    def _notify(self, rec: CommandRecord) -> None:
        with self._lock:
            subs = list(self._subscribers)
        for fn in subs:
            try:
                fn(rec)
            except Exception:
                log.exception("command log subscriber failed")
