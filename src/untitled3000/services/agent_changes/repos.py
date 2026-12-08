r"""Repositories nested inside a project folder (async, wx-free).

A checkpoint records git facts for the repository holding the project root and for every
repository found inside it (``parcels/.git``, a submodule's ``.git`` file …): a project folder
that is no repository but holds several gets facts for each. See ``docs/dev/agent-changes.md``,
"What a new checkpoint records".

The search is bounded — the prompt waits for the checkpoint, and WSL / network folders are
slow:

* **A WSL project**: ``find`` inside the distribution (:func:`~untitled3000.core.wsl.
  wsl_command`, argv only — the project's path travels as the ``cd`` argument), the
  arguments of :func:`~untitled3000.core.agent_scan.repo_find_args`; at most
  :data:`FIND_TIMEOUT_S` and :data:`FIND_MAX_OUTPUT`. When it cannot run: the walk.
* **Anything else**: a walk with ``os.scandir`` on the scans' worker threads, at most
  :data:`WALK_MAX_ENTRIES` entries and :data:`WALK_BUDGET_S`.

Both look at most :data:`~untitled3000.core.agent_scan.REPO_DEPTH` folders deep, do not
follow links, do not enter ``.git`` folders, prune the built-in ignored names, installed
dependencies (``node_modules``, ``.venv`` …: ``REPO_PRUNE``), ``.untitled/local`` and the
bare names of ``history.exclude``, and stop at
:data:`~untitled3000.core.agent_changes.MAX_NESTED_REPOS` repositories. Never raises for an I/O
problem (logged; an incomplete result).
"""

from __future__ import annotations

import logging
import ntpath
import os
import stat
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from untitled3000.core import agent_scan as sc
from untitled3000.core.agent_changes import MAX_NESTED_REPOS
from untitled3000.core.ignore import BUILTIN_IGNORES, BUILTIN_PATHS
from untitled3000.core.paths import path_key, wsl_parts
from untitled3000.core.wsl import WSL_EXE_ENV, is_service_error, wsl_command
from untitled3000.services.agent_changes import scan

log = logging.getLogger(__name__)

#: seconds the ``find`` in a distribution may run (a running distribution answers in well
#: under a second; booting a stopped one takes a few)
FIND_TIMEOUT_S = 6.0
#: bytes of ``find`` output read at most
FIND_MAX_OUTPUT = 1024 * 1024
#: the walk: folder entries looked at, and seconds, at most
WALK_MAX_ENTRIES = 20_000
WALK_BUDGET_S = 2.0
#: seconds the walk is awaited beyond its budget (a share that hangs keeps its thread)
WALK_GRACE_S = 2.0


@dataclass(frozen=True, slots=True)
class RepoScan:
    """``roots``: the nested repositories' folders (absolute, the project's spelling,
    sorted). ``complete`` False: a bound was hit or the search failed — there may be more.
    ``how``: ``wsl`` (find in the distribution), ``walk`` or ``""`` (nothing ran)."""

    roots: tuple[str, ...] = ()
    complete: bool = True
    how: str = ""


def walk_repos(
    root: str,
    *,
    depth: int = sc.REPO_DEPTH,
    names: Sequence[str] = (),
    dirs: Sequence[str] = (),
    max_repos: int = MAX_NESTED_REPOS,
    max_entries: int = WALK_MAX_ENTRIES,
    budget_s: float = WALK_BUDGET_S,
    clock: Callable[[], float] = time.monotonic,
) -> RepoScan:
    """Folders at most ``depth`` levels below ``root`` holding a ``.git`` (folder or file),
    breadth first (blocking: run it on a worker thread). Links and junctions are not
    followed, ``.git`` folders not entered; pruned: ``names`` + built-in names +
    :data:`~untitled3000.core.agent_scan.REPO_PRUNE`, ``dirs``, ``.untitled/local``."""
    prune = frozenset((*BUILTIN_IGNORES, *sc.REPO_PRUNE, *names))
    prune_dirs = frozenset(dirs)
    local = tuple(tuple(p.strip("/").split("/")) for p in BUILTIN_PATHS)
    start = clock()
    seen = 0
    found: list[str] = []
    level: list[tuple[str, tuple[str, ...]]] = [(root, ())]
    for d in range(max(0, depth) + 1):
        below: list[tuple[str, tuple[str, ...]]] = []
        for folder, rel in level:
            try:
                with os.scandir(folder) as it:
                    entries = list(it)
            except OSError:
                continue
            for e in entries:
                seen += 1
                if seen > max_entries or clock() - start > budget_s:
                    return RepoScan(tuple(sorted(found)), False, "walk")
                if e.name == ".git":
                    if d > 0:
                        if len(found) >= max_repos:
                            return RepoScan(tuple(sorted(found)), False, "walk")
                        found.append(folder)
                    continue
                if d >= depth or e.name in prune or e.name in prune_dirs:
                    continue
                try:
                    st = e.stat(follow_symlinks=False)
                    junction = e.is_junction()
                except OSError:
                    continue
                here = (*rel, e.name)
                if (
                    not stat.S_ISDIR(st.st_mode)
                    or junction
                    or any(here[-len(p) :] == p for p in local)
                ):
                    continue
                below.append((e.path, here))
        level = below
    return RepoScan(tuple(sorted(found)), True, "walk")


async def find_repos_in_wsl(
    root: str,
    *,
    exe: str,
    names: Sequence[str] = (),
    dirs: Sequence[str] = (),
    max_repos: int = MAX_NESTED_REPOS,
    run: scan.FindRunner | None = None,
    timeout: float = FIND_TIMEOUT_S,
) -> RepoScan | None:
    """``find`` inside the distribution of the WSL path ``root``. None: it could not be used
    (the caller walks instead)."""
    parts = wsl_parts(root)
    if parts is None:
        return None
    distro, linux_root = parts
    inner = ["find", *sc.repo_find_args(sc.REPO_DEPTH, names, dirs, BUILTIN_PATHS)]
    argv = wsl_command(exe, distro, linux_root, inner, env={"LC_ALL": "C"})
    env = {**os.environ, **WSL_EXE_ENV}
    try:
        got = await (run or scan.run_capped)(argv, env, timeout, FIND_MAX_OUTPUT)
    except OSError as e:
        log.info("agent changes: find in %s could not start: %s", distro, e)
        return None
    if not got.cut and (
        is_service_error(got.returncode)
        or got.returncode not in (0, 1)
        # 1: usable when it only met unreadable folders or ones removed meanwhile
        or (got.returncode == 1 and not scan.harmless(got.stderr))
    ):
        msg = got.stderr.decode("utf-8", "replace").strip().splitlines()
        log.info(
            "agent changes: looking for repositories in %s failed (%s): %s",
            distro,
            got.returncode,
            msg[0] if msg else "",
        )
        return None
    rels, skipped = sc.parse_repo_find(got.stdout, cut=bool(got.cut))
    if skipped:
        log.info("agent changes: %d folders in %s cannot be reached from Windows", skipped, root)
    roots = [ntpath.join(root, *rel.split("/")) for rel in rels]
    complete = not got.cut and len(roots) <= max_repos
    return RepoScan(tuple(roots[:max_repos]), complete, "wsl")


async def nested_repos(
    root: str | os.PathLike[str],
    patterns: Sequence[str] = (),
    *,
    wsl_exe: Callable[[], str | None] | None = None,
    run: scan.FindRunner | None = None,
) -> RepoScan:
    """The repositories nested inside the project ``root`` (not the one holding it):
    ``find`` in the distribution for a WSL path, else (or when that cannot run) the walk.
    ``patterns``: gitignore-style lists whose bare names need not be looked into
    (``history.exclude``). ``wsl_exe``: finds ``wsl.exe`` (default: the shared lookup of
    ``services.wsl``)."""
    r = os.fspath(root)
    names, dirs = sc.prune_names(patterns)
    try:
        if wsl_parts(r) is not None:
            if wsl_exe is None:
                from untitled3000.services.wsl import PROGRAMS

                wsl_exe = PROGRAMS.exe
            exe = wsl_exe()
            if exe is not None:
                got = await find_repos_in_wsl(r, exe=exe, names=names, dirs=dirs, run=run)
                if got is not None:
                    return got
        try:
            return await scan.in_pool(
                "repos:" + path_key(r),
                lambda: walk_repos(r, names=names, dirs=dirs),
                WALK_BUDGET_S + WALK_GRACE_S,
            )
        except scan.Hung as e:
            log.info("agent changes: looking for repositories in %s: %s", r, e)
            return RepoScan((), False, "walk")
    except Exception:
        log.exception("agent changes: looking for repositories in %s failed", r)
        return RepoScan((), False, "")
