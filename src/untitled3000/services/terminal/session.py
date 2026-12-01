"""One terminal process: a PTY plus the threads around it (no wx).

:class:`TerminalProcess` owns a :class:`~untitled3000.services.terminal.pty.PtyBackend`:

* :meth:`~TerminalProcess.start` spawns it on a **reader thread** (starting a program takes
  milliseconds — never on the GUI thread), which then reads its output in a loop;
* output is **batched**: the reader appends to a pending list and posts one delivery to the
  GUI thread through the dispatcher's ``post`` (a burst of reads = one callback); when the
  GUI falls behind by more than :data:`HIGH_WATER` characters the reader waits, so a
  ``cat`` of a huge file throttles the child instead of filling memory;
* input, resizes and the kill go through a **writer thread** (a child that does not read
  its input must never block the GUI on a full pipe);
* the last :data:`TRANSCRIPT_CHARS` characters of output are kept (:attr:`transcript`:
  tests, diagnostics, the prompt heuristic's fallback);
* at the end the exit code is delivered once (``on_exit(code, error)``) after the last
  output.

Callbacks (``on_started(pid)``, ``on_output(text)``, ``on_exit(code, error)``) always run
on the GUI thread (through ``post``); every public method is safe to call from it.
"""

from __future__ import annotations

import logging
import queue
import threading
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from untitled3000.services.terminal.pty import PtyBackend, spawn_pty

log = logging.getLogger(__name__)

HIGH_WATER = 1 << 20  # characters of undelivered output before the reader waits
TRANSCRIPT_CHARS = 256 * 1024

type Post = Callable[[Callable[[], None]], None]
type Spawner = Callable[..., PtyBackend]


class TerminalProcess:
    def __init__(
        self,
        argv: Sequence[str],
        *,
        env: Mapping[str, str],
        cwd: str | None,
        post: Post,
        cols: int = 80,
        rows: int = 24,
        on_started: Callable[[int | None], None] | None = None,
        on_output: Callable[[str], None] | None = None,
        on_exit: Callable[[int | None, str | None], None] | None = None,
        spawner: Spawner = spawn_pty,
        transcript_chars: int = TRANSCRIPT_CHARS,
    ) -> None:
        self.argv = tuple(argv)
        self.env = dict(env)
        self.cwd = cwd
        self.cols, self.rows = cols, rows
        self._post = post
        self._on_started = on_started
        self._on_output = on_output
        self._on_exit = on_exit
        self._spawner = spawner
        self.pid: int | None = None
        self.exit_code: int | None = None
        self.error: str | None = None  # why it could not start
        self.state = "new"  # new → starting → running → exited
        self._backend: PtyBackend | None = None
        self._ready = threading.Event()
        self._cond = threading.Condition()
        self._pending: list[str] = []
        self._pending_chars = 0
        self._scheduled = False
        self._held = False  # the GUI asked for no more output until it caught up
        self._killed = False
        self._writes: queue.SimpleQueue[tuple[Any, ...] | None] = queue.SimpleQueue()
        self._transcript: deque[str] = deque()
        self._transcript_len = 0
        self._transcript_cap = transcript_chars
        self.output_chars = 0  # everything delivered so far

    # -- lifecycle ------------------------------------------------------------------------
    def start(self) -> None:
        if self.state != "new":
            raise RuntimeError("already started")
        self.state = "starting"
        threading.Thread(target=self._reader, name="u3k-pty-read", daemon=True).start()
        threading.Thread(target=self._writer, name="u3k-pty-write", daemon=True).start()

    @property
    def alive(self) -> bool:
        return self.state in ("starting", "running")

    def kill(self) -> None:
        """End the whole process tree (asynchronously; ``on_exit`` follows)."""
        self._killed = True
        backend = self._backend
        if backend is not None:
            backend.kill()
        with self._cond:
            self._cond.notify_all()  # a reader waiting for the GUI must see the kill

    # -- input ----------------------------------------------------------------------------
    def write(self, data: str) -> None:
        if data and self.alive:
            self._writes.put(("w", data))

    def resize(self, cols: int, rows: int) -> None:
        cols, rows = max(2, int(cols)), max(1, int(rows))
        if (cols, rows) == (self.cols, self.rows):
            return
        self.cols, self.rows = cols, rows
        if self.alive:
            self._writes.put(("r", cols, rows))

    # -- output ---------------------------------------------------------------------------
    @property
    def transcript(self) -> str:
        """The most recent output (at most ``transcript_chars``)."""
        return "".join(self._transcript)

    def hold(self, held: bool) -> None:  # GUI thread
        """Stop (``True``) / resume delivering output: the reader then blocks at
        :data:`HIGH_WATER` while the GUI still has a backlog of its own (W-22)."""
        if held == self._held:
            return
        self._held = held
        if not held:
            self._deliver()

    def _deliver(self, force: bool = False) -> None:  # GUI thread
        if self._held and not force:
            return  # stays pending (and _scheduled): resumed by hold(False)
        with self._cond:
            chunks, self._pending = self._pending, []
            self._pending_chars = 0
            self._scheduled = False
            self._cond.notify_all()
        if not chunks:
            return
        text = "".join(chunks)
        self.output_chars += len(text)
        self._transcript.append(text)
        self._transcript_len += len(text)
        while self._transcript_len > self._transcript_cap and len(self._transcript) > 1:
            self._transcript_len -= len(self._transcript.popleft())
        if self._transcript_len > self._transcript_cap:
            only = self._transcript.pop()[-self._transcript_cap :]
            self._transcript.append(only)
            self._transcript_len = len(only)
        if self._on_output is not None:
            self._on_output(text)

    # -- threads --------------------------------------------------------------------------
    def _reader(self) -> None:
        try:
            backend = self._spawner(
                self.argv, env=self.env, cwd=self.cwd, cols=self.cols, rows=self.rows
            )
        except Exception as e:
            log.info("terminal: could not start %s: %s", self.argv, e)
            self._finish(None, str(e) or type(e).__name__)
            return
        self._backend = backend
        self.pid = backend.pid
        self._ready.set()
        if self._killed:
            backend.kill()
        self._post(self._started)
        while True:
            data = backend.read()
            if data is None:
                break
            with self._cond:
                self._pending.append(data)
                self._pending_chars += len(data)
                schedule = not self._scheduled
                self._scheduled = True
                while self._pending_chars > HIGH_WATER and not self._killed:
                    if schedule:
                        self._post(self._deliver)
                        schedule = False
                    self._cond.wait(0.5)
            if schedule:
                self._post(self._deliver)
        code = backend.exit_code()
        backend.close()
        self._finish(code, None)

    def _started(self) -> None:
        if self.state == "starting":
            self.state = "running"
        if self._on_started is not None:
            self._on_started(self.pid)

    def _finish(self, code: int | None, error: str | None) -> None:
        self._ready.set()
        self._writes.put(None)

        def done() -> None:
            self._deliver(force=True)  # whatever is still pending comes first
            self.exit_code = code
            self.error = error
            self.state = "exited"
            if self._on_exit is not None:
                self._on_exit(code, error)

        self._post(done)

    def _writer(self) -> None:
        self._ready.wait()
        while True:
            item = self._writes.get()
            backend = self._backend
            if item is None or backend is None:
                return
            try:
                if item[0] == "w":
                    backend.write(item[1])
                else:
                    backend.resize(item[1], item[2])
            except Exception:
                log.debug("terminal: write / resize failed", exc_info=True)
