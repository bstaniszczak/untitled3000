r"""Files modified since a checkpoint in a project whose tree is not watched (async, wx-free).

The I/O of ``core/agent_scan.py`` (the decisions and the clock are there; the behaviour is in
``docs/dev/agent-changes.md``, "Projects without file events"):

* **A WSL project** (``\\wsl.localhost\<distro>\…``): ``find`` runs inside the distribution
  (``wsl.exe`` through :func:`~untitled3000.core.wsl.wsl_command`, the wrapper the git runner
  uses: cd, own session, killed with ``wsl.exe``), after ``date`` prints the distribution's
  clock. Output NUL-separated, capped (:data:`FIND_MAX_OUTPUT`), time-limited
  (:data:`FIND_TIMEOUT_S`); paths come back as ``\\wsl.localhost`` paths under the project.
  When ``wsl.exe`` or ``find`` cannot be used (no WSL, a ``find`` without ``-printf``), the
  walk below runs instead.
* **Anything else** (a network share, ``files.watch.force_polling``, a failed watch): a
  walk with ``os.scandir`` on a worker thread, bounded by entries
  (:data:`WALK_MAX_ENTRIES`) and time (:data:`WALK_BUDGET_S`).

Both leave out what the project ignores (``ignored(path, is_dir)``: the project index's
rule, the one its tree watch uses) and return at most ``max_files`` paths;
:class:`ScanResult` ``complete`` False = a bound was hit (the list may be incomplete).
Never raises for an I/O problem (logged; an incomplete empty result).
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import logging
import ntpath
import os
import stat
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from untitled3000.core import agent_scan as sc
from untitled3000.core.async_bridge import DaemonThreadPool
from untitled3000.core.ignore import BUILTIN_IGNORES, BUILTIN_PATHS
from untitled3000.core.paths import PathClass, classify_path, path_key, wsl_parts
from untitled3000.core.wsl import WSL_EXE_ENV, is_service_error, wsl_command
from untitled3000.services import process

log = logging.getLogger(__name__)

#: seconds the ``find`` in a distribution may run (booting a stopped one included)
FIND_TIMEOUT_S = 15.0
#: bytes of ``find`` output read at most (then it is stopped: incomplete)
FIND_MAX_OUTPUT = 8 * 1024 * 1024
#: records of ``find`` looked at at most (ignored files included; then: incomplete)
FIND_MAX_RECORDS = 50_000
#: the walk: folder entries looked at, and seconds, at most (then: incomplete)
WALK_MAX_ENTRIES = 100_000
WALK_BUDGET_S = 5.0
#: seconds a walk (or the ignore filter) is awaited beyond its budget: a share that hangs
#: in one call leaves its thread behind (a daemon thread of :func:`pool`; one per project)
WALK_GRACE_S = 10.0
#: worker threads of the scans
POOL_THREADS = 4
#: stderr kept of ``find``
STDERR_BYTES = 64 * 1024

type Ignored = Callable[[Path, bool], bool]


@dataclass(frozen=True, slots=True)
class ScanResult:
    """``paths``: files modified after the checkpoint (absolute, the project's spelling).
    ``complete`` False: a bound was hit or the scan failed — more may have changed.
    ``how``: ``wsl`` (find in the distribution), ``walk`` or ``""`` (nothing ran)."""

    paths: tuple[str, ...] = ()
    complete: bool = True
    how: str = ""
    detail: str = ""


@dataclass(frozen=True, slots=True)
class FindRun:
    """What :func:`run_capped` saw: exit code (None: stopped), output, why it was stopped
    (``""``: it ended), the editor's clock (ms) when the first line arrived."""

    returncode: int | None
    stdout: bytes
    stderr: bytes = b""
    cut: str = ""
    first_line_ms: int | None = None


type FindRunner = Callable[[Sequence[str], Mapping[str, str], float, int], Awaitable[FindRun]]


def _now_ms() -> int:
    return int(time.time() * 1000)


async def run_capped(
    argv: Sequence[str],
    env: Mapping[str, str],
    timeout: float,
    max_bytes: int,
    *,
    clock: Callable[[], int] = _now_ms,
) -> FindRun:
    """Run ``argv``, keep at most ``max_bytes`` of its stdout and stop it (its whole tree)
    after ``timeout`` seconds (reading, exit and stderr together) or once more arrived. Notes
    the editor's clock when the first ``\\n`` arrives. Raises ``OSError`` when it cannot
    start; cancelled, the process tree is killed and the stderr reader cancelled."""
    async with process.running(argv, env=env) as proc:
        assert proc.stdout is not None and proc.stderr is not None
        err = asyncio.ensure_future(process.read_capped(proc.stderr, STDERR_BYTES))
        buf = bytearray()
        first: int | None = None
        cut = ""
        rc: int | None = None
        stderr = b""
        try:
            async with asyncio.timeout(timeout):
                while chunk := await proc.stdout.read(process.CHUNK_SIZE):
                    if first is None and b"\n" in chunk:
                        first = clock()
                    buf += chunk
                    if len(buf) > max_bytes:
                        cut = "too much output"
                        break
                if not cut:
                    rc = await proc.wait()
                    stderr = await err
        except TimeoutError:
            cut = f"no answer in {timeout:g} s"
        finally:
            if not err.done():  # cut, timed out or cancelled
                err.cancel()
        if cut:
            await process.kill_tree(proc)
            with contextlib.suppress(BaseException):
                await err
            return FindRun(None, bytes(buf[:max_bytes]), b"", cut, first)
    return FindRun(rc, bytes(buf), stderr, "", first)


#: ``find`` messages (``LC_ALL=C``) that leave its output usable: a folder it may not read,
#: a file or folder removed while it ran (the agent is busy)
_HARMLESS = (b"Permission denied", b"No such file or directory")


def _harmless(stderr: bytes) -> bool:
    """``find`` exited 1 only for :data:`_HARMLESS` reasons."""
    lines = [ln for ln in stderr.splitlines() if ln.strip()]
    return all(any(m in ln for m in _HARMLESS) for ln in lines)


_pool: DaemonThreadPool | None = None


def pool() -> DaemonThreadPool:
    """The scans' worker threads: daemon threads of their own, so a share that hangs can
    neither starve the loop's default executor nor keep the editor from exiting."""
    global _pool
    if _pool is None:
        _pool = DaemonThreadPool(POOL_THREADS, name="u3k-agent-scan")
    return _pool


#: project key → the walk / filter thread still running for it (one per project at most)
_busy: dict[str, concurrent.futures.Future[object]] = {}


class Hung(Exception):
    """The share did not answer within the bound (the thread is left running)."""


async def in_pool[T](key: str, fn: Callable[[], T], timeout: float) -> T:
    """``fn()`` on :func:`pool`, awaited at most ``timeout`` seconds. Raises :class:`Hung`
    when it does not end in time — or when the previous one of the project ``key`` still
    has not (no second thread is started for a share that hangs)."""
    prev = _busy.get(key)
    if prev is not None and not prev.done():
        raise Hung("a previous search of this folder has not finished")
    fut = pool().submit(fn)
    _busy[key] = fut
    try:
        return await asyncio.wait_for(asyncio.shield(asyncio.wrap_future(fut)), timeout)
    except TimeoutError:
        raise Hung(f"the folder did not answer in {timeout:g} s") from None


class ScanGate:
    """At most one scan per project at a time (loop thread). A request while one runs
    waits for it: with the same start time it gets that scan's result, else it runs after
    it. Every scan is bounded in time, so a waiter is too."""

    def __init__(self) -> None:
        self._running: dict[str, tuple[int, asyncio.Task[ScanResult]]] = {}

    def running(self, key: str) -> bool:
        cur = self._running.get(key)
        return cur is not None and not cur[1].done()

    async def run(
        self, key: str, since_ms: int, start: Callable[[], Awaitable[ScanResult]]
    ) -> ScanResult:
        loop = asyncio.get_running_loop()
        while (cur := self._running.get(key)) is not None:
            since, task = cur
            if task.done() or task.get_loop() is not loop:
                self._running.pop(key, None)
                break
            if since == since_ms:
                return await asyncio.shield(task)
            await asyncio.wait({task})
        task: asyncio.Task[ScanResult] = asyncio.ensure_future(start())
        self._running[key] = (since_ms, task)

        def gone(t: asyncio.Task[ScanResult]) -> None:
            cur = self._running.get(key)
            if cur is not None and cur[1] is t:
                del self._running[key]

        task.add_done_callback(gone)
        return await asyncio.shield(task)


#: the editor's one gate
GATE = ScanGate()


async def find_in_wsl(
    root: str,
    since_ms: int,
    *,
    exe: str,
    ignored: Ignored,
    names: Sequence[str] = (),
    dirs: Sequence[str] = (),
    max_files: int,
    run: FindRunner | None = None,
    clock: Callable[[], int] = _now_ms,
    timeout: float = FIND_TIMEOUT_S,
) -> ScanResult | None:
    """``find`` inside the distribution of the WSL path ``root``. None: it could not be used
    (the caller walks instead)."""
    parts = wsl_parts(root)
    if parts is None:
        return None
    distro, linux_root = parts
    inner = [
        "sh",
        "-c",
        sc.FIND_SCRIPT,
        "u3k",
        *sc.find_args(sc.prefilter_minutes(since_ms, clock()), names, dirs, BUILTIN_PATHS),
    ]
    argv = wsl_command(exe, distro, linux_root, inner, env={"LC_ALL": "C"})
    env = {**os.environ, **WSL_EXE_ENV}
    if run is None:

        async def default(a: Sequence[str], e: Mapping[str, str], t: float, m: int) -> FindRun:
            return await run_capped(a, e, t, m, clock=clock)

        run = default
    try:
        got = await run(argv, env, timeout, FIND_MAX_OUTPUT)
    except OSError as e:
        log.info("agent changes: find in %s could not start: %s", distro, e)
        return None
    out = sc.parse_find_output(got.stdout, cut=bool(got.cut))
    if not got.cut and (
        is_service_error(got.returncode)
        or got.returncode not in (0, 1)
        # 1: usable when it ran (its clock line came) and only met unreadable folders or
        # files removed meanwhile; else e.g. a find without -printf
        or (got.returncode == 1 and (out.remote_ns is None or not _harmless(got.stderr)))
    ):
        msg = got.stderr.decode("utf-8", "replace").strip().splitlines()
        log.info(
            "agent changes: find in %s failed (%s): %s",
            distro,
            got.returncode,
            msg[0] if msg else "",
        )
        return None
    offset = sc.clock_offset_ms(out.remote_ns, got.first_line_ms)
    limit = sc.threshold_ns(since_ms, offset_ms=offset)
    complete = not got.cut and len(out.entries) <= FIND_MAX_RECORDS
    newer = [
        ntpath.join(root, *rel.split("/"))
        for mtime, rel in out.entries[:FIND_MAX_RECORDS]
        if mtime > limit
    ]

    def keep() -> tuple[list[str], bool]:
        # the ignore rule may read .gitignore files (over the share): not on the loop
        kept: list[str] = []
        for host in newer:
            if ignored(Path(host), False):
                continue
            if len(kept) >= max_files:
                return kept, False
            kept.append(host)
        return kept, True

    try:
        paths, room = await in_pool(path_key(root), keep, WALK_BUDGET_S + WALK_GRACE_S)
    except Hung as e:
        return ScanResult((), False, "wsl", str(e))
    if out.skipped:
        log.info("agent changes: %d names in %s cannot be reached from Windows", out.skipped, root)
    return ScanResult(tuple(paths), complete and room, "wsl", got.cut)


def walk_modified(
    root: str,
    limit_ns: int,
    ignored: Ignored,
    *,
    names: Sequence[str] = (),
    dirs: Sequence[str] = (),
    max_files: int,
    max_entries: int = WALK_MAX_ENTRIES,
    budget_s: float = WALK_BUDGET_S,
    clock: Callable[[], float] = time.monotonic,
) -> ScanResult:
    """Regular files under ``root`` whose mtime is above ``limit_ns`` (blocking: run it on a
    worker thread). Links are not followed; pruned: ``names`` + built-in names (files and
    folders), ``dirs`` (folders), ``.untitled/local``, and every folder ``ignored``."""
    prune = frozenset((*BUILTIN_IGNORES, *names))
    prune_dirs = frozenset(dirs)
    local = tuple(p.strip("/").split("/") for p in BUILTIN_PATHS)
    start = clock()
    seen = 0
    paths: list[str] = []
    stack: list[tuple[str, tuple[str, ...]]] = [(root, ())]
    while stack:
        folder, rel = stack.pop()
        try:
            with os.scandir(folder) as it:
                entries = list(it)
        except OSError:
            continue
        for e in entries:
            seen += 1
            if seen > max_entries or clock() - start > budget_s:
                return ScanResult(tuple(paths), False, "walk", "bound reached")
            if e.name in prune:
                continue
            try:
                st = e.stat(follow_symlinks=False)
            except OSError:
                continue
            here = (*rel, e.name)
            if stat.S_ISDIR(st.st_mode):
                if e.name in prune_dirs or any(here[-len(p) :] == tuple(p) for p in local):
                    continue
                if not ignored(Path(e.path), True):
                    stack.append((e.path, here))
            elif stat.S_ISREG(st.st_mode) and st.st_mtime_ns > limit_ns:
                if ignored(Path(e.path), False):
                    continue
                if len(paths) >= max_files:
                    return ScanResult(tuple(paths), False, "walk", "too many files")
                paths.append(e.path)
    return ScanResult(tuple(paths), True, "walk")


async def modified_since(
    root: str | os.PathLike[str],
    since_ms: int,
    *,
    ignored: Ignored,
    patterns: Sequence[str] = (),
    max_files: int,
    wsl_exe: Callable[[], str | None] | None = None,
    run: FindRunner | None = None,
    clock: Callable[[], int] = _now_ms,
    path_class: Callable[[str], PathClass] = classify_path,
    gate: ScanGate | None = None,
) -> ScanResult:
    """The files of the project ``root`` modified after ``since_ms`` (the editor's clock):
    ``find`` in the distribution for a WSL path, else (or when that cannot run) the walk.
    ``patterns``: gitignore-style lists whose bare names need not be looked into (the
    project's ``exclude``, ``history.exclude``). ``wsl_exe``: finds ``wsl.exe`` (default:
    the shared lookup of ``services.wsl``). One scan per project at a time (``gate``,
    default :data:`GATE`)."""
    r = os.fspath(root)

    def start() -> Awaitable[ScanResult]:
        return _modified_since(
            r,
            since_ms,
            ignored=ignored,
            patterns=patterns,
            max_files=max_files,
            wsl_exe=wsl_exe,
            run=run,
            clock=clock,
            path_class=path_class,
        )

    return await (gate or GATE).run(path_key(r), since_ms, start)


async def _modified_since(
    r: str,
    since_ms: int,
    *,
    ignored: Ignored,
    patterns: Sequence[str],
    max_files: int,
    wsl_exe: Callable[[], str | None] | None,
    run: FindRunner | None,
    clock: Callable[[], int],
    path_class: Callable[[str], PathClass],
) -> ScanResult:
    names, dirs = sc.prune_names(patterns)
    try:
        if wsl_parts(r) is not None:
            if wsl_exe is None:
                from untitled3000.services.wsl import PROGRAMS

                wsl_exe = PROGRAMS.exe
            exe = wsl_exe()
            if exe is not None:
                got = await find_in_wsl(
                    r,
                    since_ms,
                    exe=exe,
                    ignored=ignored,
                    names=names,
                    dirs=dirs,
                    max_files=max_files,
                    run=run,
                    clock=clock,
                )
                if got is not None:
                    return got
        # a remote clock (a share, a mapped network drive, WSL without find) is not
        # measured here: the wider slack
        offset = None if path_class(r) == "remote" else 0
        limit = sc.threshold_ns(since_ms, offset_ms=offset)
        try:
            return await in_pool(
                path_key(r),
                lambda: walk_modified(
                    r, limit, ignored, names=names, dirs=dirs, max_files=max_files
                ),
                WALK_BUDGET_S + WALK_GRACE_S,
            )
        except Hung as e:
            log.info("agent changes: %s: %s", r, e)
            return ScanResult((), False, "walk", str(e))
    except Exception as e:
        log.exception("agent changes: looking for changed files in %s failed", r)
        return ScanResult((), False, "", str(e) or type(e).__name__)
