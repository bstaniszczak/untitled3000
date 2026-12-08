"""The agent changes review in a project whose tree is not watched: the pure part of the
"what was modified since the newest checkpoint" scan (wx-free, no I/O). See
``docs/dev/agent-changes.md``, "Projects without file events".

The review learns that a file changed from the project index's tree watch. A WSL folder, a
network share, ``files.watch.force_polling`` or a native watch that could not be set up give the
tree no watch (backend ``"none"``): no event ever comes. There the review looks for files
whose modification time is after the newest checkpoint (``services/agent_changes/scan.py``
does the I/O: ``find`` inside the WSL distribution, else a bounded walk) and notes them
exactly like watcher events. This module decides:

* **when** (:func:`needs_scan`): only for a tree whose watch was set up and is not native —
  a watched project never scans;
* **the clock** (:func:`threshold_ns`): checkpoint times are the editor's clock, file times
  the file system's. For WSL the scan prints the distribution's clock first and the offset
  is measured (:func:`clock_offset_ms`); it is taken when the line *arrives*, so a late
  arrival makes the offset smaller and the threshold earlier — more files, never fewer.
  :data:`SLACK_MS` covers coarse kernel timestamps (a file written right after the
  checkpoint can carry a time a few ms before it). An unmeasured remote clock (a network
  share) gets the wider :data:`UNMEASURED_SLACK_MS`;
* **the ``find`` command** (:func:`find_args`): argv only, never a shell string with paths:
  ``-type f``, pruned ``.git`` / caches / ``.untitled/local`` and the bare folder names of the
  ignore lists (:func:`prune_names`), ``-mmin`` as a generous pre-filter (relative to the
  distribution's own clock, so skew does not matter there), mtime and path NUL-separated;
* **its output** (:func:`parse_find_output`).
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

from untitled3000.core.ignore import BUILTIN_IGNORES, BUILTIN_PATHS

#: ms a file's time may lie before the checkpoint and still count as "after it" (coarse
#: kernel timestamps: Linux stamps files with the timer tick, up to ~10 ms behind)
SLACK_MS = 50
#: the same when the file system's clock was not measured (a network share): its clock may
#: be a little off the editor's
UNMEASURED_SLACK_MS = 2000
#: added to the checkpoint's age for ``find -mmin`` (only a pre-filter: starting
#: ``wsl.exe`` — booting the distribution — takes seconds)
PREFILTER_MARGIN_MS = 5 * 60 * 1000

#: the first line of the scan's output: the distribution's clock in ns (``date +%s%N``)
CLOCK_TAG = b"u3k-clock "
#: runs ``date`` then ``find "$@"`` (the arguments of :func:`find_args`) — constant: no path
#: is ever part of a shell string
FIND_SCRIPT = 'printf "u3k-clock %s\\n" "$(date +%s%N 2>/dev/null)"\nexec find "$@"'
#: ``-printf`` of each file: ``<mtime seconds.fraction>\t<./rel path>\0``
FIND_FORMAT = "%T@\\t%p\\0"

_BARE = re.compile(r"[A-Za-z0-9._+@~-]+")
#: characters a Windows path cannot hold (a Linux name with one is not reachable as such)
_WINDOWS_BAD = frozenset('\\:*?"<>|') | frozenset(chr(c) for c in range(32))


def needs_scan(*, watch_started: bool, tree_watched: bool) -> bool:
    """A project's changes must be looked for by a scan: its tree watch was set up (or
    failed) and is not a native one (WSL, a network share, ``force_polling``, a failed
    watch). While the watch is still being set up: not yet."""
    return watch_started and not tree_watched


def clock_offset_ms(remote_ns: int | None, received_ms: int | None) -> int | None:
    """The file system's clock minus the editor's (ms): ``remote_ns`` printed there,
    ``received_ms`` the editor's time when the line arrived. None: not measured."""
    if remote_ns is None or received_ms is None:
        return None
    return remote_ns // 1_000_000 - received_ms


def threshold_ns(since_ms: int, *, offset_ms: int | None) -> int:
    """A file whose mtime (ns, the file system's clock) is above this was modified after a
    checkpoint taken at ``since_ms`` (the editor's clock). ``offset_ms``: the file system's
    clock minus the editor's (0 = the same machine), None = not measured (assumed 0 with a
    wider slack)."""
    slack = UNMEASURED_SLACK_MS if offset_ms is None else SLACK_MS
    return (since_ms + (offset_ms or 0) - slack) * 1_000_000


def prefilter_minutes(since_ms: int, now_ms: int) -> int:
    """``find -mmin -N``: whole minutes that surely cover the time since the checkpoint."""
    return max(1, math.ceil((now_ms - since_ms + PREFILTER_MARGIN_MS) / 60_000))


def prune_names(patterns: Iterable[str]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """``(names, folder_names)`` of the gitignore-style ``patterns`` that are a bare name
    (no ``/`` inside, no glob, no negation): ``node_modules`` (a file or folder of that name
    anywhere) → names, ``.venv/`` (folders only) → folder names. Everything below them is
    ignored anyway, so the scan need not look inside."""
    names: list[str] = []
    dirs: list[str] = []
    for raw in patterns:
        p = raw.strip()
        only_dirs = p.endswith("/")
        p = p.rstrip("/")
        if not p or p in (".", "..") or _BARE.fullmatch(p) is None:
            continue
        target = dirs if only_dirs else names
        if p not in target:
            target.append(p)
    return tuple(names), tuple(d for d in dirs if d not in names)


def _prune_expr(names: Sequence[str], dirs: Sequence[str], paths: Sequence[str]) -> list[str]:
    """``( -name n -o … -o ( -type d ( -name d … ) ) -o -path */p … ) -prune``: the names
    (+ :data:`~untitled3000.core.ignore.BUILTIN_IGNORES`), folder names and paths ``find``
    does not look into."""
    every = list(dict.fromkeys([*BUILTIN_IGNORES, *names]))
    prune: list[str] = []
    for n in every:
        prune += [*(["-o"] if prune else []), "-name", n]
    if dirs:
        inner: list[str] = []
        for d in dirs:
            inner += [*(["-o"] if inner else []), "-name", d]
        prune += ["-o", "(", "-type", "d", "(", *inner, ")", ")"]
    for p in paths:
        prune += ["-o", "-path", "*/" + p.strip("/")]
    return ["(", *prune, ")", "-prune"]


#: folders below a project root looked into for nested repositories (``a/b/c/.git``)
REPO_DEPTH = 3
#: names the search for nested repositories never looks into, whatever ``history.exclude``
#: says: installed dependencies (a package with a ``.git`` is no repository of the project)
REPO_PRUNE: tuple[str, ...] = (
    "node_modules",
    "bower_components",
    ".venv",
    "venv",
    ".tox",
    ".nox",
    "site-packages",
)


def repo_find_args(
    depth: int = REPO_DEPTH,
    names: Sequence[str] = (),
    dirs: Sequence[str] = (),
    paths: Sequence[str] = BUILTIN_PATHS,
) -> list[str]:
    """The arguments of ``find`` (after the program name), run in the project folder, that
    print — NUL-terminated — every folder at most ``depth`` levels below it holding a
    ``.git`` (a folder, or the file of a submodule / linked worktree); ``.`` is the project's
    own. A ``.git`` folder is never entered; the pruned names, folders and paths are those
    of :func:`find_args` plus :data:`REPO_PRUNE`; mount points are not crossed."""
    return [
        ".",
        "-xdev",
        "-ignore_readdir_race",
        "-maxdepth",
        str(max(0, depth) + 1),
        "-name",
        ".git",
        "-prune",
        "-printf",
        "%h\\0",
        "-o",
        *_prune_expr([*REPO_PRUNE, *names], dirs, paths),
    ]


def parse_repo_find(data: bytes, *, cut: bool = False) -> tuple[list[str], int]:
    """The output of :func:`repo_find_args`: the repositories' folders relative to the
    project (sorted, ``/`` separators; the project's own ``.`` left out) and how many names
    were skipped (no UTF-8, or not reachable from Windows: :func:`usable_rel`). ``cut``: the
    output was cut short — the last record may be partial and is dropped."""
    records = data.split(b"\0")
    tail = records.pop()
    if tail and not cut:
        records.append(tail)
    found: set[str] = set()
    skipped = 0
    for raw in records:
        try:
            rel = raw.decode("utf-8")
        except UnicodeDecodeError:
            skipped += 1
            continue
        rel = rel.rpartition("\n")[2] if not rel.startswith(".") else rel  # a warning line
        if rel in (".", ""):
            continue
        rel = rel.removeprefix("./")
        if not usable_rel(rel):
            skipped += 1
            continue
        found.add(rel)
    return sorted(found), skipped


def find_args(
    minutes: int,
    names: Sequence[str] = (),
    dirs: Sequence[str] = (),
    paths: Sequence[str] = BUILTIN_PATHS,
) -> list[str]:
    """The arguments of ``find`` (after the program name), run in the project folder:
    regular files modified in the last ``minutes`` (a pre-filter), not below a pruned name
    (``names`` + :data:`~untitled3000.core.ignore.BUILTIN_IGNORES`), folder (``dirs``) or
    relative path at any depth (``paths``, e.g. ``.untitled/local``); printed as
    :data:`FIND_FORMAT`."""
    head = [*_prune_expr(names, dirs, paths), "-o"]
    return [
        ".",
        # global options first: stay on the project's file system (a mount point inside
        # it — /mnt/c, /proc — is not walked); a file removed while find runs is no error
        "-xdev",
        "-ignore_readdir_race",
        *head,
        "-type",
        "f",
        "-mmin",
        f"-{max(1, minutes)}",
        "-printf",
        FIND_FORMAT,
    ]


@dataclass(frozen=True, slots=True)
class FindOutput:
    """The parsed output of the scan in a distribution: its clock (ns, None: not printed)
    and ``(mtime ns, relative path with /)`` of every complete record."""

    remote_ns: int | None = None
    entries: list[tuple[int, str]] = field(default_factory=lambda: [])
    skipped: int = 0  # records that are no usable path (not UTF-8, not a Windows name)


def _mtime_ns(raw: bytes) -> int | None:
    sec, _, frac = raw.partition(b".")
    if not sec.isdigit() or (frac and not frac.isdigit()):
        return None
    return int(sec) * 1_000_000_000 + int((frac[:9] or b"0").ljust(9, b"0"))


def usable_rel(rel: str) -> bool:
    """A relative Linux path the editor can reach through ``\\\\wsl.localhost`` as such."""
    parts = rel.split("/")
    return all(p and p not in (".", "..") for p in parts) and not any(
        c in _WINDOWS_BAD for c in rel
    )


def parse_find_output(data: bytes, *, cut: bool = False) -> FindOutput:
    """``data``: :data:`CLOCK_TAG` + ns + ``\\n``, then NUL-terminated records of
    :data:`FIND_FORMAT`. ``cut``: the output was cut short (time-out, size cap) — the last
    record may be partial and is dropped."""
    remote: int | None = None
    body = data
    # the clock line is ours; text before it (a wsl.exe warning) is dropped
    at = 0 if data.startswith(CLOCK_TAG) else data.find(b"\n" + CLOCK_TAG) + 1
    if at > 0 or data.startswith(CLOCK_TAG):
        line, _, body = data[at:].partition(b"\n")
        value = line[len(CLOCK_TAG) :].strip()
        remote = int(value) if value.isdigit() and len(value) >= 10 else None
    records = body.split(b"\0")
    tail = records.pop()  # after the last NUL: empty when complete
    if tail and not cut:
        records.append(tail)  # a last record without its NUL (should not happen)
    entries: list[tuple[int, str]] = []
    skipped = 0
    for rec in records:
        stamp, tab, raw = rec.partition(b"\t")
        # a line of other text before a record (a warning) does not cost the record
        mtime = _mtime_ns(stamp.rpartition(b"\n")[2]) if tab else None
        if mtime is None:
            skipped += 1
            continue
        try:
            path = raw.decode("utf-8")
        except UnicodeDecodeError:
            skipped += 1
            continue
        rel = path[2:] if path.startswith("./") else path
        if not usable_rel(rel):
            skipped += 1
            continue
        entries.append((mtime, rel))
    return FindOutput(remote, entries, skipped)
