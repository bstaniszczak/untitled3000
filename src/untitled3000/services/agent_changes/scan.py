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
from untitled3000.core.ignore import BUILTIN_IGNORES, BUILTIN_PATHS
from untitled3000.core.paths import is_unc_path, wsl_parts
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
    after ``timeout`` seconds or once more arrived. Notes the editor's clock when the first
    ``\\n`` arrives. Raises ``OSError`` when it cannot start."""
    async with process.running(argv, env=env) as proc:
        assert proc.stdout is not None and proc.stderr is not None
        err = asyncio.ensure_future(process.read_capped(proc.stderr, STDERR_BYTES))
        buf = bytearray()
        first: int | None = None
        cut = ""
        try:
            async with asyncio.timeout(timeout):
                while chunk := await proc.stdout.read(process.CHUNK_SIZE):
                    if first is None and b"\n" in chunk:
                        first = clock()
                    buf += chunk
                    if len(buf) > max_bytes:
                        cut = "too much output"
                        break
        except TimeoutError:
            cut = f"no answer in {timeout:g} s"
        if cut:
            await process.kill_tree(proc)
            err.cancel()
            with contextlib.suppress(BaseException):
                await err
            return FindRun(None, bytes(buf[:max_bytes]), b"", cut, first)
        rc = await proc.wait()
        stderr = await err
    return FindRun(rc, bytes(buf), stderr, "", first)


def _permission_only(stderr: bytes) -> bool:
    """``find`` exited 1 only because some folders could not be read (LC_ALL=C)."""
    lines = [ln for ln in stderr.splitlines() if ln.strip()]
    return all(b"Permission denied" in ln for ln in lines)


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
    if not got.cut and (
        is_service_error(got.returncode)
        or got.returncode not in (0, 1)
        or (got.returncode == 1 and not _permission_only(got.stderr))
    ):
        msg = got.stderr.decode("utf-8", "replace").strip().splitlines()
        log.info(
            "agent changes: find in %s failed (%s): %s",
            distro,
            got.returncode,
            msg[0] if msg else "",
        )
        return None
    out = sc.parse_find_output(got.stdout, cut=bool(got.cut))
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

    paths, room = await asyncio.to_thread(keep)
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
) -> ScanResult:
    """The files of the project ``root`` modified after ``since_ms`` (the editor's clock):
    ``find`` in the distribution for a WSL path, else (or when that cannot run) the walk.
    ``patterns``: gitignore-style lists whose bare names need not be looked into (the
    project's ``exclude``, ``history.exclude``). ``wsl_exe``: finds ``wsl.exe`` (default:
    the shared lookup of ``services.wsl``)."""
    r = os.fspath(root)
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
        # a remote clock is not measured here (a share): the wider slack
        offset = None if is_unc_path(r) else 0
        limit = sc.threshold_ns(since_ms, offset_ms=offset)
        return await asyncio.to_thread(
            walk_modified, r, limit, ignored, names=names, dirs=dirs, max_files=max_files
        )
    except Exception as e:
        log.exception("agent changes: looking for changed files in %s failed", r)
        return ScanResult((), False, "", str(e) or type(e).__name__)
