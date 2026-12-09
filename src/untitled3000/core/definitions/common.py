"""Shared pieces of the built-in go-to-definition (``core/definitions``).

* :class:`Location` — a found definition: path, 0-based line, UTF-8 byte column (what
  Scintilla and the LSP models use) and a title for the list shown when there are several.
* :class:`ProjectIndex` — the project's files by extension (one walk, kept a few seconds),
  file texts (kept while their mtime and size hold; an open tab's unsaved text wins) and
  the PHP / Twig files of ``vendor/`` that are worth reading (kept until ``composer.lock``
  changes).
* small text helpers: :func:`location`, :func:`token_at`, :func:`line_of`,
  :func:`strip_comments`.

Everything here is pure Python on plain strings and paths: no wx, safe in a worker thread.
"""

from __future__ import annotations

import os
import re
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

#: folders never walked for project files (``vendor`` has its own, narrower scan)
PRUNE_DIRS = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".idea",
        ".vscode",
        ".cache",
        ".venv",
        "venv",
        "__pycache__",
        "node_modules",
        "vendor",
        "var",
    }
)
#: generated output, relative to the project root (compiled CSS / JS, installed assets)
PRUNE_REL = frozenset({"public/build", "public/bundles", "public/assets"})
MAX_FILES = 60_000  # a walk stops here (a huge tree must not hang the click)
LISTING_TTL_S = 5.0
MAX_FILE_BYTES = 3_000_000  # larger files (bundles, dumps) are not read


@dataclass(frozen=True, slots=True)
class Location:
    """A definition: ``line`` 0-based, ``col`` / ``end_col`` UTF-8 byte columns on that
    line (``end_col`` None: a caret, not a selection)."""

    path: str
    line: int
    col: int = 0
    end_col: int | None = None
    title: str = ""


def location(path: str, text: str, start: int, end: int | None = None, title: str = "") -> Location:
    """The :class:`Location` of character offsets ``start`` (… ``end``, same line) in
    ``text``."""
    start = max(0, min(start, len(text)))
    line = text.count("\n", 0, start)
    bol = text.rfind("\n", 0, start) + 1
    col = len(text[bol:start].encode("utf-8", "surrogatepass"))
    end_col = None
    if end is not None and end > start and "\n" not in text[start:end]:
        end_col = col + len(text[start:end].encode("utf-8", "surrogatepass"))
    return Location(path, line, col, end_col, title)


def line_of(text: str, offset: int) -> tuple[str, int]:
    """``(the line around offset, the line's start offset)`` (no line break)."""
    bol = text.rfind("\n", 0, offset) + 1
    eol = text.find("\n", offset)
    if eol < 0:
        eol = len(text)
    return text[bol:eol].rstrip("\r"), bol


def token_at(text: str, offset: int, chars: str = r"\w") -> tuple[int, int] | None:
    """The run of ``chars`` (a regex character-class body) around ``offset``: the caret
    may sit right after it. None when there is none."""
    one = re.compile(f"[{chars}]")

    def ok(i: int) -> bool:
        return 0 <= i < len(text) and one.match(text, i) is not None

    if not ok(offset):
        if ok(offset - 1):
            offset -= 1
        else:
            return None
    a = offset
    while ok(a - 1):
        a -= 1
    b = offset
    while ok(b):
        b += 1
    return a, b


_BLOCK_COMMENT = re.compile(r"/\*.*?(?:\*/|\Z)", re.S)


def blank(m: re.Match[str]) -> str:
    """The match with every character but line breaks turned into a space (keeps offsets
    and line numbers)."""
    return re.sub(r"[^\n]", " ", m.group(0))


def strip_comments(text: str, *, line_comments: bool = True) -> str:
    """``/* … */`` (and ``// …`` unless inside a string or a ``url(…)``) blanked out."""
    out = _BLOCK_COMMENT.sub(blank, text)
    if line_comments:
        out = re.sub(r"(?<![:\w/\"'])//[^\n]*", blank, out)
    return out


def name_pattern(name: str, *, sass: bool = False) -> str:
    """A regex for an identifier; Sass treats ``-`` and ``_`` in names as the same."""
    if not sass:
        return re.escape(name)
    return "".join("[-_]" if ch in "-_" else re.escape(ch) for ch in name)


# -- the project's files ------------------------------------------------------------------------
@dataclass
class _Cached:
    stamp: tuple[int, int]
    text: str


@dataclass
class ProjectIndex:
    """Files of one project root (``None``: no project, only the open file is searched)."""

    root: str | None
    overrides: dict[str, str] = field(default_factory=dict)  # path -> unsaved text
    _files: list[str] = field(default_factory=list)
    _listed_at: float = -1.0
    _texts: dict[str, _Cached] = field(default_factory=dict)
    _vendor: dict[str, tuple[float, list[str]]] = field(default_factory=dict)
    _memo: dict[tuple[str, str], tuple[tuple[int, int], object]] = field(default_factory=dict)
    _lock: threading.RLock = field(default_factory=threading.RLock)

    # -- listing ----------------------------------------------------------------------------
    def files(self, exts: Iterable[str]) -> list[str]:
        """The project's files ending in one of ``exts`` (``".scss"``; case-insensitive),
        outside :data:`PRUNE_DIRS` / :data:`PRUNE_REL`; sorted, so results are stable."""
        if self.root is None:
            return []
        wanted = tuple(e.lower() for e in exts)
        with self._lock:
            if self._listed_at < 0 or time.monotonic() - self._listed_at > LISTING_TTL_S:
                self._files = _walk(self.root)
                self._listed_at = time.monotonic()
            files = self._files
        return [f for f in files if f.lower().endswith(wanted)]

    def under(self, *rel: str) -> Path | None:
        return Path(self.root, *rel) if self.root is not None else None

    def vendor_files(self, key: str, keep: Callable[[str], bool]) -> list[str]:
        """Files below ``vendor/`` (two levels of packages, then everything) for which
        ``keep(path with / separators)`` holds; kept until ``composer.lock`` changes."""
        if self.root is None:
            return []
        vendor = os.path.join(self.root, "vendor")
        lock = os.path.join(self.root, "composer.lock")
        try:
            stamp = os.stat(lock).st_mtime
        except OSError:
            stamp = 0.0
        with self._lock:
            hit = self._vendor.get(key)
            if hit is not None and hit[0] == stamp:
                return hit[1]
        found: list[str] = []
        if os.path.isdir(vendor):
            for dirpath, dirnames, filenames in os.walk(vendor):
                dirnames[:] = [
                    d for d in dirnames if d not in (".git", "node_modules", "tests", "Tests")
                ]
                for name in filenames:
                    p = os.path.join(dirpath, name)
                    if keep(p.replace("\\", "/")):
                        found.append(p)
        found.sort()
        with self._lock:
            self._vendor[key] = (stamp, found)
        return found

    # -- reading ----------------------------------------------------------------------------
    def read(self, path: str | os.PathLike[str]) -> str | None:
        """A file's text (an open tab's unsaved text first); None when unreadable."""
        p = os.fspath(path)
        if p in self.overrides:
            return self.overrides[p]
        try:
            st = os.stat(p)
        except OSError:
            return None
        if st.st_size > MAX_FILE_BYTES or not os.path.isfile(p):
            return None
        stamp = (st.st_mtime_ns, st.st_size)
        with self._lock:
            hit = self._texts.get(p)
            if hit is not None and hit.stamp == stamp:
                return hit.text
        try:
            with open(p, "rb") as f:
                data = f.read()
        except OSError:
            return None
        text = data.decode("utf-8", "replace").replace("\r\n", "\n")
        with self._lock:
            self._texts[p] = _Cached(stamp, text)
        return text

    def memo[T](self, kind: str, path: str, build: Callable[[str], T]) -> T | None:
        """``build(text)`` of a file, kept while the file is unchanged (parsed routes,
        selectors …)."""
        text = self.read(path)
        if text is None:
            return None
        if path in self.overrides:
            return build(text)
        try:
            st = os.stat(path)
            stamp = (st.st_mtime_ns, st.st_size)
        except OSError:
            return build(text)
        key = (kind, path)
        with self._lock:
            hit = self._memo.get(key)
            if hit is not None and hit[0] == stamp:
                return hit[1]  # type: ignore[return-value]
        value = build(text)
        with self._lock:
            self._memo[key] = (stamp, value)
        return value


def _walk(root: str) -> list[str]:
    out: list[str] = []
    root_n = os.path.normpath(root)
    for dirpath, dirnames, filenames in os.walk(root_n):
        rel = os.path.relpath(dirpath, root_n).replace("\\", "/")
        rel = "" if rel == "." else rel + "/"
        dirnames[:] = sorted(
            d
            for d in dirnames
            if d not in PRUNE_DIRS and not d.startswith(".") and f"{rel}{d}" not in PRUNE_REL
        )
        for name in filenames:
            out.append(os.path.join(dirpath, name))
            if len(out) >= MAX_FILES:
                return sorted(out)
    return sorted(out)


_indexes: dict[str, ProjectIndex] = {}
_indexes_lock = threading.Lock()


def index_for(root: str | None, overrides: dict[str, str] | None = None) -> ProjectIndex:
    """The shared :class:`ProjectIndex` of ``root`` with this request's unsaved texts."""
    if root is None:
        return ProjectIndex(None, dict(overrides or {}))
    key = os.path.normcase(os.path.normpath(root))
    with _indexes_lock:
        idx = _indexes.get(key)
        if idx is None:
            idx = _indexes[key] = ProjectIndex(os.path.normpath(root))
    idx.overrides = dict(overrides or {})
    return idx


def forget(root: str | None = None) -> None:
    """Drop the cached index of ``root`` (all of them: None)."""
    with _indexes_lock:
        if root is None:
            _indexes.clear()
        else:
            _indexes.pop(os.path.normcase(os.path.normpath(root)), None)
