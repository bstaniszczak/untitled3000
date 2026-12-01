"""File watching for plugins (Plugin API 1.3.0, ``ctx.watch``): the pure rules.

``ui/plugins/watch.py`` turns a plugin's ``ctx.watch(paths_or_globs, fn, …)`` into watches
of the editor's :class:`~untitled3000.core.watch.FileWatcher` and hands the plugin batches
of events; everything that needs no wx and no file system lives here:

* :func:`plan_watch` — what to watch: **concrete paths** (a ``Path``, or a string without
  glob characters ``* ? [ {``; relative ones are relative to the root) become file watches
  — or folder watches once a ``stat`` says the path is a folder — and **globs** become tree
  watches of a base folder: the root for a relative glob, the leading folders without glob
  characters for an absolute one. A glob without ``/`` matches file names (in every folder
  below the base when ``recursive``, else only directly in it); one with ``/`` matches the
  whole path relative to the base (``core/globs.py`` syntax: ``**``, ``{a,b}`` …).
* :class:`Matcher` — whether a path a tree watch reports belongs to the watch: the
  patterns, the project's excludes (``"exclude"`` of ``project.json`` and the built-in
  names ``.git``, ``__pycache__`` … — never ``.gitignore``) for globs under the project
  root, and never the editor's own temporary files of an atomic save.
* :class:`EventBatch` — the events of one debounce window, coalesced per path: what the
  plugin gets is the difference between the start and the end of the window (created then
  deleted = nothing; deleted then created = modified; a rename = one ``moved`` when nothing
  else touched either path).
* :func:`flush_delay` — the debounce: a batch goes out ``debounce`` after the last event,
  but at the latest ``max(1 s, 4 * debounce)`` after its first one (a steady stream of
  changes still arrives).
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePath
from typing import Any, Literal

from untitled3000.core.globs import compile_glob
from untitled3000.core.ignore import IgnoreRules

__all__ = [
    "MAX_BATCH",
    "MAX_DEBOUNCE_MS",
    "MAX_TARGETS",
    "MAX_WATCHES",
    "BatchItem",
    "EventBatch",
    "EventKind",
    "Matcher",
    "TreeSpec",
    "WatchPlan",
    "check_debounce",
    "flush_delay",
    "is_editor_temp",
    "plan_watch",
]

type EventKind = Literal["created", "modified", "deleted", "moved"]

MAX_WATCHES = 64
"""Watches one plugin may have at a time (``ValueError`` beyond)."""
MAX_TARGETS = 256
"""Paths / globs in one watch."""
MAX_BATCH = 10_000
"""Events in one batch; the rest of a flood is dropped (and noted in the Plugins log)."""
MAX_DEBOUNCE_MS = 10_000

_GLOB_CHARS = frozenset("*?[{")
# the editor's atomic save writes ".<name>.<random hex>.u3k-tmp" next to the file
# (core/safe_write.py); versions before 0.6 wrote ".<name>.u3k-tmp-<pid>"
_EDITOR_TEMP = re.compile(r"^\..+\.(?:[0-9a-f]+\.u3k-tmp|u3k-tmp-\d+)$")


def is_editor_temp(name: str) -> bool:
    """A temporary file of the editor's atomic save (never shown to plugins)."""
    return _EDITOR_TEMP.fullmatch(name) is not None


def check_debounce(value: Any) -> int:
    """``debounce_ms``: an int in 0..10000 (``TypeError`` / ``ValueError``)."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"debounce_ms must be an int, not {type(value).__name__}")
    if not 0 <= value <= MAX_DEBOUNCE_MS:
        raise ValueError(f"debounce_ms must be between 0 and {MAX_DEBOUNCE_MS}")
    return value


def flush_delay(first_at: float, last_at: float, now: float, debounce_s: float) -> float:
    """Seconds until a batch whose first event came at ``first_at`` and last at ``last_at``
    goes out (0: now)."""
    due = min(last_at + debounce_s, first_at + max(1.0, 4 * debounce_s))
    return max(0.0, due - now)


# == what to watch ==============================================================================
@dataclass(frozen=True, slots=True)
class TreeSpec:
    """A tree watch of ``base``: ``patterns`` relative to it (``/`` separated; empty = a
    folder the plugin named — everything in it), ``deep`` = the OS watch must be
    recursive."""

    base: Path
    patterns: tuple[str, ...] = ()
    deep: bool = True


@dataclass(frozen=True, slots=True)
class WatchPlan:
    """:func:`plan_watch`'s answer: ``paths`` to ``stat`` (a file → file watch, a folder →
    :class:`TreeSpec` without patterns) and ``trees`` for the globs, one per base folder."""

    paths: tuple[Path, ...] = ()
    trees: tuple[TreeSpec, ...] = ()


def _is_glob(s: str) -> bool:
    return any(c in _GLOB_CHARS for c in s)


def _targets(value: Any) -> list[str | PurePath]:
    if isinstance(value, str | PurePath):
        return [value]
    if isinstance(value, os.PathLike):
        return [Path(os.fspath(value))]  # pyright: ignore[reportUnknownArgumentType]
    if not isinstance(value, Iterable) or isinstance(value, bytes | dict):
        raise TypeError("paths_or_globs must be a path, a glob or a list of them")
    out: list[str | PurePath] = []
    for item in value:  # pyright: ignore[reportUnknownVariableType]
        if isinstance(item, str | PurePath):
            out.append(item)
        elif isinstance(item, os.PathLike):
            out.append(Path(os.fspath(item)))  # pyright: ignore[reportUnknownArgumentType]
        else:
            raise TypeError(f"not a path or a glob: {item!r}")
    return out


def plan_watch(value: Any, root: Path | None, *, recursive: bool) -> WatchPlan:
    """What ``ctx.watch(value, …)`` watches (see the module docstring). ``TypeError`` /
    ``ValueError`` for bad arguments: empty, too many, an empty string, a relative path or
    glob without ``root``."""
    if not isinstance(recursive, bool):
        raise TypeError("recursive must be True or False")
    targets = _targets(value)
    if not targets:
        raise ValueError("nothing to watch: give at least one path or glob")
    if len(targets) > MAX_TARGETS:
        raise ValueError(f"at most {MAX_TARGETS} paths / globs in one watch")
    paths: list[Path] = []
    trees: dict[tuple[str, bool], list[str]] = {}
    bases: dict[str, Path] = {}
    for t in targets:
        s = os.fspath(t)
        if not s.strip():
            raise ValueError("an empty path or glob")
        if isinstance(t, PurePath) or not _is_glob(s):
            p = Path(s)
            if not p.is_absolute():
                if root is None:
                    raise ValueError(f"{s!r} is relative and no project is open: give root=")
                p = root / p
            paths.append(Path(os.path.normpath(p)))
            continue
        base, pattern = _split_glob(s, root)
        deep = recursive or "/" in pattern or "**" in pattern
        key = (os.path.normcase(str(base)), deep)
        bases.setdefault(key[0], base)
        trees.setdefault(key, [])
        if pattern not in trees[key]:
            trees[key].append(pattern)
    specs = tuple(TreeSpec(bases[k], tuple(pats), deep) for (k, deep), pats in trees.items())
    unique: dict[str, Path] = {}
    for p in paths:
        unique.setdefault(os.path.normcase(str(p)), p)
    return WatchPlan(tuple(unique.values()), specs)


def _split_glob(s: str, root: Path | None) -> tuple[Path, str]:
    """``(base folder, pattern relative to it)`` of a glob."""
    norm = s.replace("\\", "/")
    if not os.path.isabs(s) and not norm.startswith("/"):
        if root is None:
            raise ValueError(f"{s!r} is relative and no project is open: give root=")
        pattern = norm
        while pattern.startswith("./"):
            pattern = pattern[2:]
        if not pattern or pattern.startswith("../") or "/../" in pattern:
            raise ValueError(f"a glob may not leave its folder: {s!r}")
        return root, pattern
    parts = norm.split("/")
    lead: list[str] = []
    for i, part in enumerate(parts):
        if _is_glob(part):
            rest = "/".join(parts[i:])
            break
        lead.append(part)
    else:  # no glob character after all (cannot happen: _is_glob(s) was true)
        raise ValueError(f"not a glob: {s!r}")
    if ".." in rest.split("/"):
        raise ValueError(f"a glob may not leave its folder: {s!r}")
    base = "/".join(lead) or "/"
    if re.fullmatch(r"[A-Za-z]:", base):
        base += "/"
    return Path(os.path.normpath(base)), rest


# == which events belong to a watch =============================================================
def relative_to(path: str, base: str, *, case_sensitive: bool) -> str | None:
    """``path`` relative to ``base`` with ``/`` separators; ``""`` for the base itself, None
    outside it."""
    p = path.replace("\\", "/").rstrip("/")
    b = base.replace("\\", "/").rstrip("/")
    a, c = (p, b) if case_sensitive else (p.casefold(), b.casefold())
    if a == c:
        return ""
    if c and a.startswith(c + "/"):
        return p[len(b) + 1 :]
    return None


class Matcher:
    """Whether an event's path belongs to a tree watch (thread-safe: it runs on the OS
    watcher's thread). ``recursive``: the plugin's ``recursive`` (for patterns without
    ``/`` and for folders). ``project_root`` + ``excludes``: the project's exclude rules,
    applied to glob watches below the project root."""

    def __init__(
        self,
        spec: TreeSpec,
        *,
        recursive: bool,
        case_sensitive: bool,
        project_root: Path | None = None,
        excludes: Sequence[str] = (),
    ) -> None:
        self.spec = spec
        self.recursive = recursive
        self.case_sensitive = case_sensitive
        self._base = str(spec.base)
        self._names = [
            compile_glob(p, case_sensitive=case_sensitive) for p in spec.patterns if "/" not in p
        ]
        self._paths = [
            compile_glob(p, case_sensitive=case_sensitive) for p in spec.patterns if "/" in p
        ]
        self._root = str(project_root) if project_root is not None and spec.patterns else None
        self._rules = (
            IgnoreRules(str(project_root), excludes, use_ignore_files=False)
            if self._root is not None
            else None
        )

    def ignored(self, path: Path) -> bool:
        """The opposite of :meth:`matches` (a ``FileWatcher.watch_tree`` ``ignore``)."""
        return not self.matches(path)

    def matches(self, path: Path, is_dir: bool = False) -> bool:
        if is_editor_temp(path.name):
            return False
        s = str(path)
        rel = relative_to(s, self._base, case_sensitive=self.case_sensitive)
        if not rel:
            return False
        if self._rules is not None and self._root is not None:
            in_project = relative_to(s, self._root, case_sensitive=self.case_sensitive)
            if in_project and self._rules.is_ignored(in_project, is_dir):
                return False
        if not self.spec.patterns:
            return self.recursive or "/" not in rel
        name = rel.rsplit("/", 1)[-1]
        if (self.recursive or "/" not in rel) and any(rx.fullmatch(name) for rx in self._names):
            return True
        return any(rx.fullmatch(rel) for rx in self._paths)


# == batching ===================================================================================
@dataclass(frozen=True, slots=True)
class BatchItem:
    """One coalesced event: ``kind``, ``path``, ``dest`` (``moved``), ``stat`` = ``(mtime_ns,
    size)`` of the file as it is now (None for ``deleted`` or when unknown)."""

    kind: EventKind
    path: Path
    dest: Path | None = None
    stat: tuple[int, int] | None = None


@dataclass(slots=True)
class _Entry:
    path: Path
    before: bool  # existed when the window began
    now: bool  # exists now
    stat: tuple[int, int] | None = None


@dataclass(slots=True)
class _Move:
    src: Path
    dest: Path
    stat: tuple[int, int] | None


@dataclass(slots=True)
class EventBatch:
    """The events of one debounce window, coalesced per path (see the module docstring).
    ``case_sensitive``: how paths compare (False on Windows)."""

    case_sensitive: bool = True
    _order: dict[tuple[str, ...], _Entry | _Move] = field(default_factory=dict)
    _keys: dict[str, tuple[str, ...]] = field(default_factory=dict)  # path → its move slot

    def _key(self, path: Path) -> str:
        s = str(path)
        return s if self.case_sensitive else s.casefold()

    def __len__(self) -> int:
        return len(self._order)

    def __bool__(self) -> bool:
        return bool(self._order)

    def _unmove(self, key: str) -> None:
        """A path of a pending move is touched again: the move becomes a deletion of its
        source and a creation of its destination."""
        slot = self._keys.get(key)
        if slot is None:
            return
        move = self._order.pop(slot)
        assert isinstance(move, _Move)
        for k in slot[1:]:
            self._keys.pop(k, None)
        self._apply("deleted", move.src, None)
        self._apply("created", move.dest, move.stat)

    def add(
        self,
        kind: Literal["created", "modified", "deleted"],
        path: Path,
        stat: tuple[int, int] | None = None,
    ) -> None:
        self._unmove(self._key(path))
        self._apply(kind, path, stat)

    def _apply(self, kind: str, path: Path, stat: tuple[int, int] | None) -> None:
        slot = ("p", self._key(path))
        entry = self._order.get(slot)
        if entry is None:
            before = kind != "created"
            self._order[slot] = _Entry(path, before, kind != "deleted", stat)
            return
        assert isinstance(entry, _Entry)
        entry.now = kind != "deleted"
        entry.path = path
        entry.stat = stat if entry.now else None

    def add_move(self, src: Path, dest: Path, stat: tuple[int, int] | None = None) -> None:
        ks, kd = self._key(src), self._key(dest)
        self._unmove(ks)
        self._unmove(kd)
        if ks == kd or ("p", ks) in self._order or ("p", kd) in self._order:
            self._apply("deleted", src, None)
            self._apply("created", dest, stat)
            return
        slot = ("m", ks, kd)
        self._order[slot] = _Move(src, dest, stat)
        self._keys[ks] = slot
        self._keys[kd] = slot

    def drain(self) -> list[BatchItem]:
        """The coalesced events in the order their paths first appeared; the batch is empty
        afterwards."""
        out: list[BatchItem] = []
        for item in self._order.values():
            if isinstance(item, _Move):
                out.append(BatchItem("moved", item.src, item.dest, item.stat))
            elif item.before and item.now:
                out.append(BatchItem("modified", item.path, None, item.stat))
            elif item.now:
                out.append(BatchItem("created", item.path, None, item.stat))
            elif item.before:
                out.append(BatchItem("deleted", item.path))
        self._order = {}
        self._keys = {}
        return out
