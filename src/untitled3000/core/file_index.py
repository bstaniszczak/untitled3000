"""Per-root file index for Goto Anything (and the Python find-in-files fallback).

Paths are stored relative to the root with ``/`` separators (what the fuzzy matcher sees);
:meth:`FileIndex.abspath` / :meth:`FileIndex.relpath` convert. Roots may be drive roots
(``C:\\``), UNC shares or ``\\\\wsl.localhost\\…`` — they are only joined/compared, never
special-cased.

Building (:meth:`FileIndex.build`, a coroutine for the :class:`AsyncRuntime` loop):

* **rg** — ``rg --files`` (respects ignore files natively, fast), streamed;
* **walk** — iterative ``os.scandir`` with :class:`IgnoreRules` in an executor thread,
  used when rg is unavailable or fails to start.

Both stream batches (``on_batch``, called on the loop thread) and are cancellable: cancelling
the awaiting task kills rg / stops the walker thread. The result replaces the index content
atomically; ``version`` is bumped on every change.

Incremental updates for the file watcher: :meth:`add`, :meth:`remove`,
:meth:`remove_prefix`; :meth:`refresh` rescans one subtree (``sidebar.refresh_folder``). A
changed ignore file should trigger ``rules.invalidate()`` + a full :meth:`build`.

Thread-safety: mutations and snapshots take a lock; :meth:`paths` returns an immutable tuple
cached per version, so readers (Goto matcher in a worker thread) never see partial updates.
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys
import threading
from collections.abc import Callable, Iterable
from pathlib import Path

from untitled3000.core import bundled, programs
from untitled3000.core.ignore import IgnoreRules
from untitled3000.services.process import iter_lines, read_capped, running

log = logging.getLogger(__name__)

IS_WINDOWS = sys.platform == "win32"
BATCH_SIZE = 2000
# remove_prefixes: up to this many folders one str.startswith(tuple) per path is faster;
# beyond it, looking each path's ancestors up in a set (100 000 paths: 3 ms for one folder,
# 65 ms vs 35 ms for 300)
_PREFIX_TUPLE_MAX = 64

BatchCallback = Callable[[list[str]], None]


def _under_any(rel: str, folders: set[str]) -> bool:
    """``rel`` is one of ``folders`` or inside one of them."""
    if rel in folders:
        return True
    i = rel.rfind("/")
    while i > 0:
        if rel[:i] in folders:
            return True
        i = rel.rfind("/", 0, i)
    return False


# Shared by `rg --files` and the rg search backend: make rg's view match IgnoreRules.
RG_COMMON_ARGS: tuple[str, ...] = (
    "--no-config",
    "--hidden",
    "--no-require-git",
    "--no-ignore-global",
)


def resolve_rg(setting: str | None = None, *, tools: Path | None = None) -> str | None:
    """ripgrep executable: the ``search.rg_path`` setting (a path or a command name) → ``rg``
    on PATH (or winget's folder) → the ``rg`` bundled with an installed build
    (:mod:`untitled3000.core.bundled`; ``tools`` overrides its folder) → None (callers fall
    back to pure Python)."""
    if setting:
        value = os.path.expandvars(os.path.expanduser(setting.strip().strip('"')))
        if os.path.isfile(value):
            return os.path.abspath(value)
        found = programs.which(value)
        if found:
            return found
        log.warning("search.rg_path %r not found; trying rg on PATH", setting)
    found = programs.which("rg") or _winget_rg()
    if found:
        return found
    shipped = bundled.program("rg", tools)
    return shipped[0] if shipped else None


def _winget_rg() -> str | None:
    """ripgrep installed with winget but not on PATH (the winget ``Links`` folder is not
    always on PATH): ``%LOCALAPPDATA%\\Microsoft\\WinGet\\Packages\\BurntSushi.ripgrep.*``."""
    if os.name != "nt":
        return None
    base = os.environ.get("LOCALAPPDATA")
    if not base:
        return None
    pkgs = Path(base) / "Microsoft" / "WinGet" / "Packages"
    links = Path(base) / "Microsoft" / "WinGet" / "Links" / "rg.exe"
    if links.is_file():
        return str(links)
    try:
        found = sorted(pkgs.glob("BurntSushi.ripgrep*/*/rg.exe"), reverse=True)  # newest first
    except OSError:
        return None
    return str(found[0]) if found else None


def normalize_root(root: str | os.PathLike[str]) -> str:
    return os.path.normpath(os.path.abspath(os.fspath(root)))


def to_rel(root: str, path: str | os.PathLike[str]) -> str | None:
    """Root-relative ``/`` path of ``path`` (absolute, or relative to the CWD), None if outside.

    Comparison is case-insensitive on Windows. ``root`` must be normalised
    (:func:`normalize_root`).
    """
    p = os.path.normpath(os.path.abspath(os.fspath(path)))
    nr, np_ = os.path.normcase(root), os.path.normcase(p)
    if np_ == nr:
        return ""
    base = nr if nr.endswith(os.sep) else nr + os.sep
    if not np_.startswith(base):
        return None
    rel = p[len(base) :]
    return rel.replace(os.sep, "/") if os.sep != "/" else rel


def from_rel(root: str, rel: str) -> Path:
    return Path(os.path.join(root, *rel.split("/"))) if rel else Path(root)


def decode_path(raw: bytes) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("utf-8", "surrogateescape")


def _norm_rel(rel: str) -> str:
    rel = rel.replace("\\", "/").strip("/")
    while rel.startswith("./"):
        rel = rel[2:]
    return "" if rel == "." else rel


# -- listing backends -------------------------------------------------------------------------


class RgError(RuntimeError):
    pass


def rg_files_argv(rg: str, rules: IgnoreRules, subdir: str = "") -> list[str]:
    argv = [rg, "--files", *RG_COMMON_ARGS, "--path-separator", "/"]
    if not rules.use_ignore_files:
        argv.append("--no-ignore")
    for g in rules.rg_globs():
        argv += ["--glob", g]
    if subdir:
        argv += ["--", subdir]
    return argv


async def list_files_rg(
    rg: str,
    root: str,
    rules: IgnoreRules,
    *,
    subdir: str = "",
    on_batch: BatchCallback | None = None,
) -> list[str]:
    """``rg --files`` in ``root`` (or its ``subdir``). Raises ``OSError`` if rg cannot start,
    :class:`RgError` if it fails without output."""
    out: list[str] = []
    async with running(rg_files_argv(rg, rules, subdir), cwd=root) as proc:
        assert proc.stdout is not None and proc.stderr is not None
        err_task = asyncio.ensure_future(read_capped(proc.stderr, 1 << 16))
        try:
            async for raw in iter_lines(proc.stdout):
                batch = [_norm_rel(decode_path(b)) for b in raw if b]
                out.extend(batch)
                if on_batch is not None and batch:
                    on_batch(batch)
            rc = await proc.wait()
            err = await err_task
        finally:
            err_task.cancel()
    # 0 = files listed, 1 = nothing found, 2 = errors (e.g. unreadable dirs; output is partial)
    if rc == 2:
        msg = err.decode("utf-8", "replace").strip()
        if not out:
            raise RgError(msg or "rg --files failed")
        log.warning("rg --files in %s reported errors: %s", root, msg[:500])
    return out


def list_files_walk(
    root: str,
    rules: IgnoreRules,
    *,
    subdir: str = "",
    cancel: threading.Event | None = None,
    on_batch: BatchCallback | None = None,
    batch_size: int = BATCH_SIZE,
) -> list[str]:
    """Blocking ``os.scandir`` walk honouring ``rules``. Symlinks/junctions are skipped (as
    rg does without ``--follow``). Stops early (returning what it has) when ``cancel`` is set."""
    out: list[str] = []
    pending: list[str] = []
    subdir = _norm_rel(subdir)
    if subdir and rules.is_ignored(subdir, True):
        return out
    stack: list[str] = [subdir]
    while stack:
        if cancel is not None and cancel.is_set():
            break
        rel_dir = stack.pop()
        abs_dir = os.path.join(root, *rel_dir.split("/")) if rel_dir else root
        try:
            it = os.scandir(abs_dir)
        except OSError:
            continue
        subdirs: list[str] = []
        with it:
            for entry in it:
                try:
                    if entry.is_symlink() or entry.is_junction():
                        continue
                    is_dir = entry.is_dir(follow_symlinks=False)
                except OSError:
                    continue
                name = entry.name
                if rules.is_ignored_entry(rel_dir, name, is_dir):
                    continue
                rel = f"{rel_dir}/{name}" if rel_dir else name
                if is_dir:
                    subdirs.append(rel)
                else:
                    pending.append(rel)
        stack.extend(reversed(sorted(subdirs)))
        if len(pending) >= batch_size:
            out.extend(pending)
            if on_batch is not None:
                on_batch(pending)
            pending = []
    if pending:
        out.extend(pending)
        if on_batch is not None:
            on_batch(pending)
    return out


async def list_files(
    root: str,
    rules: IgnoreRules,
    *,
    rg_path: str | None,
    subdir: str = "",
    on_batch: BatchCallback | None = None,
) -> tuple[list[str], str]:
    """List files with rg if possible, else the walk. Returns ``(paths, backend)``."""
    if rg_path:
        try:
            return await list_files_rg(rg_path, root, rules, subdir=subdir, on_batch=on_batch), "rg"
        except (OSError, RgError) as e:
            log.warning("rg file listing failed (%s); falling back to a directory walk", e)
    loop = asyncio.get_running_loop()
    cancel = threading.Event()
    thread_cb: BatchCallback | None = None
    if on_batch is not None:
        cb = on_batch

        def to_loop(batch: list[str]) -> None:
            loop.call_soon_threadsafe(cb, batch)

        thread_cb = to_loop

    try:
        paths = await loop.run_in_executor(
            None,
            lambda: list_files_walk(root, rules, subdir=subdir, cancel=cancel, on_batch=thread_cb),
        )
    except asyncio.CancelledError:
        cancel.set()
        raise
    return paths, "walk"


# -- the index --------------------------------------------------------------------------------


class FileIndex:
    def __init__(self, root: str | os.PathLike[str], rules: IgnoreRules | None = None) -> None:
        self.root = normalize_root(root)
        self.rules = rules if rules is not None else IgnoreRules.for_root(self.root)
        self.version = 0
        self.backend: str | None = None  # "rg" / "walk" after a build
        self.ready = False
        self._lock = threading.Lock()
        self._paths: dict[str, None] = {}  # ordered set
        self._snapshot: tuple[int, tuple[str, ...]] = (0, ())
        # changes made while a scan runs, replayed on top of its result (one per scan)
        self._journals: list[list[tuple[str, str]]] = []

    # -- reading ---------------------------------------------------------------------------

    def __len__(self) -> int:
        return len(self._paths)

    def __contains__(self, rel: object) -> bool:
        return isinstance(rel, str) and rel in self._paths

    def paths(self) -> tuple[str, ...]:
        return self.snapshot()[1]

    def snapshot(self) -> tuple[int, tuple[str, ...]]:
        """``(version, paths)`` — consistent pair, cached until the next change."""
        with self._lock:
            if self._snapshot[0] != self.version:
                self._snapshot = (self.version, tuple(self._paths))
            return self._snapshot

    def abspath(self, rel: str) -> Path:
        return from_rel(self.root, rel)

    def abspaths(self) -> list[Path]:
        root = self.root
        return [from_rel(root, r) for r in self.paths()]

    def relpath(self, path: str | os.PathLike[str]) -> str | None:
        return to_rel(self.root, path)

    # -- mutation ----------------------------------------------------------------------------

    def _to_rel(self, p: str | os.PathLike[str]) -> str | None:
        s = os.fspath(p)
        if os.path.isabs(s):
            return to_rel(self.root, s)
        return _norm_rel(s)

    def add(self, paths: Iterable[str | os.PathLike[str]], *, check_ignored: bool = True) -> int:
        """Add files (root-relative or absolute; outside/ignored ones are skipped)."""
        rels: list[str] = []
        for p in paths:
            rel = self._to_rel(p)
            if not rel or (check_ignored and self.rules.is_ignored(rel, False)):
                continue
            rels.append(rel)
        with self._lock:
            before = len(self._paths)
            for rel in rels:
                self._paths[rel] = None
                self._note("add", rel)
            added = len(self._paths) - before
            if added:
                self.version += 1
        return added

    def remove(self, paths: Iterable[str | os.PathLike[str]]) -> int:
        removed = 0
        with self._lock:
            for p in paths:
                rel = self._to_rel(p)
                if not rel:
                    continue
                self._note("remove", rel)  # also when unknown: a running scan may list it
                if self._paths.pop(rel, 0) is None:
                    removed += 1
            if removed:
                self.version += 1
        return removed

    def remove_prefix(self, directory: str | os.PathLike[str]) -> int:
        """Remove every file under ``directory`` (root-relative or absolute)."""
        return self.remove_prefixes([directory])

    def remove_prefixes(self, directories: Iterable[str | os.PathLike[str]]) -> int:
        """Remove every file under any of ``directories`` in one pass over the index (a burst
        of deleted folders cost one pass each: ~2 ms per folder at 100 000 files, W-11)."""
        rels = [r for r in (self._to_rel(d) for d in directories) if r is not None]
        if not rels:
            return 0
        with self._lock:
            for rel in rels:
                self._note("remove_prefix", rel)
            if "" in rels:
                gone = list(self._paths)
            elif len(rels) <= _PREFIX_TUPLE_MAX:
                exact = set(rels)
                pres = tuple(r + "/" for r in rels)
                gone = [p for p in self._paths if p.startswith(pres) or p in exact]
            else:  # many folders: look the ancestors of each path up instead
                exact = set(rels)
                gone = [p for p in self._paths if _under_any(p, exact)]
            for p in gone:
                del self._paths[p]
            if gone:
                self.version += 1
        return len(gone)

    def replace(
        self,
        paths: Iterable[str],
        *,
        prefix: str = "",
        journal: list[tuple[str, str]] | None = None,
    ) -> None:
        """Replace the whole index (or everything under ``prefix``) with ``paths``.
        ``journal``: changes made since the scan producing ``paths`` began (from
        :meth:`_open_journal`), applied again on top so they are not lost."""
        prefix = _norm_rel(prefix)
        with self._lock:
            if prefix:
                pre = prefix + "/"
                kept = {p: None for p in self._paths if not (p.startswith(pre) or p == prefix)}
                kept.update(dict.fromkeys(paths))
                self._paths = kept
            else:
                self._paths = dict.fromkeys(paths)
            if journal:
                self._replay(journal)
            self.version += 1

    # -- change journal (lock held unless noted) -------------------------------------------

    def _note(self, op: str, rel: str) -> None:
        for j in self._journals:
            j.append((op, rel))

    def _replay(self, journal: list[tuple[str, str]]) -> None:
        # set operations: replaying a change already contained in the scan is harmless,
        # and the last change of a path decides, as it did live
        paths = self._paths
        for op, rel in journal:
            if op == "add":
                paths[rel] = None
            elif op == "remove":
                paths.pop(rel, None)
            elif rel == "":
                paths.clear()
            else:
                pre = rel + "/"
                for p in [p for p in paths if p.startswith(pre) or p == rel]:
                    del paths[p]

    def _open_journal(self) -> list[tuple[str, str]]:
        """Start recording changes for a scan (any thread)."""
        j: list[tuple[str, str]] = []
        with self._lock:
            self._journals.append(j)
        return j

    def _close_journal(self, journal: list[tuple[str, str]]) -> None:
        with self._lock:
            self._journals = [j for j in self._journals if j is not journal]

    # -- building ----------------------------------------------------------------------------

    async def build(
        self, *, rg_path: str | None = None, on_batch: BatchCallback | None = None
    ) -> None:
        """(Re)build the whole index. The old content stays visible until it completes."""
        if not os.path.isdir(self.root):
            raise NotADirectoryError(self.root)
        journal = self._open_journal()
        try:
            paths, backend = await list_files(
                self.root, self.rules, rg_path=rg_path, on_batch=on_batch
            )
            paths.sort()
            self.replace(paths, journal=journal)
        finally:
            self._close_journal(journal)
        self.backend = backend
        self.ready = True

    async def refresh(
        self, subdir: str | os.PathLike[str] = "", *, rg_path: str | None = None
    ) -> None:
        """Rescan one subtree (root-relative or absolute) and splice it into the index."""
        rel = self._to_rel(subdir)
        if rel is None:
            raise ValueError(f"{subdir!r} is outside {self.root!r}")
        if not rel:
            await self.build(rg_path=rg_path)
            return
        if not os.path.isdir(self.abspath(rel)):
            self.remove_prefix(rel)
            return
        journal = self._open_journal()
        try:
            paths, _ = await list_files(self.root, self.rules, rg_path=rg_path, subdir=rel)
            paths.sort()
            self.replace(paths, prefix=rel, journal=journal)
        finally:
            self._close_journal(journal)
