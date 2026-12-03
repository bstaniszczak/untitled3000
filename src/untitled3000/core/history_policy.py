"""Local history: the pure decisions (limits, skipping, pruning, store keys; no I/O).

The store itself (``services/local_history``) does the disk and SQLite work; everything that
can be decided from values alone lives here so it is unit-testable:

* :class:`HistoryLimits` — the ``history.*`` settings, read once per call
  (:meth:`HistoryLimits.from_settings`), tolerant of wrong types.
* :func:`project_id` / :func:`store_key` — the folder name of a project's store and the key of
  a file inside it (normalised, case-folded on Windows, WSL / UNC spellings unified).
* :func:`skip_reason` — why a snapshot is not taken (disabled, excluded, too big, binary).
* :func:`prune_plan` — which index rows to delete: older than ``max_days``, then oldest first
  until the stored bytes fit ``max_total_mb``; the newest version of a file is never chosen.
"""

from __future__ import annotations

import hashlib
import os
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from pathspec import GitIgnoreSpec

from untitled3000.core.ignore import compile_lines
from untitled3000.core.paths import is_wsl_path, normalize_path, path_key, rel_under, safe_parts
from untitled3000.core.project_state import safe_tab_path
from untitled3000.platform import IS_WINDOWS

#: folder name (under ``history/``) of the store for files that belong to no project
NOPROJECT_ID = "_noproject"

#: the reasons the editor uses; the column is an open string (a plugin or a later feature
#: may add one), these are the ones with a meaning today
REASONS: tuple[str, ...] = ("save", "reload", "agent", "revert", "manual")

DEFAULT_EXCLUDE: tuple[str, ...] = (
    ".git/",
    "node_modules/",
    ".venv/",
    "venv/",
    "__pycache__/",
    ".mypy_cache/",
    ".ruff_cache/",
    ".pytest_cache/",
    ".tox/",
    "*.pyc",
)

BINARY_SNIFF_BYTES = 8192
_WIDE_ENCODINGS = ("utf-16", "utf-32", "utf_16", "utf_32", "utf16", "utf32")
_WIDE_BOMS = (b"\xff\xfe", b"\xfe\xff", b"\x00\x00\xfe\xff")

_MB = 1024 * 1024


@dataclass(frozen=True, slots=True)
class HistoryLimits:
    enabled: bool = True
    max_days: int = 30
    max_total_bytes: int = 500 * _MB
    max_file_bytes: int = 2048 * 1024
    exclude: tuple[str, ...] = DEFAULT_EXCLUDE

    @classmethod
    def from_settings(cls, get: Callable[[str, Any], Any]) -> HistoryLimits:
        """Read ``history.*`` through ``get(key, default)`` (``Settings.get``). A value of
        the wrong type falls back to its default; sizes and days are clamped at 0."""
        d = cls()
        exclude = get("history.exclude", None)
        return cls(
            enabled=_bool(get("history.enabled", d.enabled), d.enabled),
            max_days=_int(get("history.max_days", d.max_days), d.max_days),
            max_total_bytes=int(
                _num(get("history.max_total_mb", d.max_total_bytes / _MB), d.max_total_bytes / _MB)
                * _MB
            ),
            max_file_bytes=int(
                _num(get("history.max_file_kb", d.max_file_bytes / 1024), d.max_file_bytes / 1024)
                * 1024
            ),
            exclude=(
                tuple(str(x) for x in exclude if isinstance(x, str))
                if isinstance(exclude, list)
                else d.exclude
            ),
        )


def _bool(v: object, default: bool) -> bool:
    return v if isinstance(v, bool) else default


def _num(v: object, default: float) -> float:
    if isinstance(v, bool) or not isinstance(v, int | float):
        return default
    return max(0.0, float(v))


def _int(v: object, default: int) -> int:
    return int(_num(v, default))


# ---------------------------------------------------------------------------- keys


def project_id(root: str | os.PathLike[str] | None) -> str:
    """Folder name of the store of project ``root``: 16 hex digits of the SHA-256 of the
    :func:`~untitled3000.core.paths.path_key` (normalised, case-folded on Windows), so
    ``C:\\Work\\P``, ``c:/work/p/`` and the WSL spellings of one folder share a store.
    ``None`` → :data:`NOPROJECT_ID`."""
    if root is None:
        return NOPROJECT_ID
    return hashlib.sha256(path_key(root).encode("utf-8", "surrogatepass")).hexdigest()[:16]


def store_key(path: str | os.PathLike[str]) -> str:
    """The key of a file in the index (``path_key``: one string per file on this OS)."""
    return path_key(path)


def display_path(path: str | os.PathLike[str]) -> str:
    """The normalised path with its original case, for showing."""
    return str(normalize_path(path))


def project_for(
    path: str | os.PathLike[str], roots: Iterable[str | os.PathLike[str]]
) -> str | None:
    """The deepest of ``roots`` that contains ``path`` (as given), or ``None``."""
    best: str | None = None
    p = str(normalize_path(path))
    for r in roots:
        rs = str(normalize_path(r))
        if rel_under(p, rs) is not None and (best is None or len(rs) > len(best)):
            best = rs
    return best


# ---------------------------------------------------------------------------- skipping


def looks_binary(data: bytes, encoding: str | None = None) -> bool:
    """NUL byte in the first :data:`BINARY_SNIFF_BYTES` — except UTF-16 / UTF-32 text, whose
    code units are full of NULs (named by ``encoding`` or announced by a BOM)."""
    if encoding is not None and encoding.lower().replace("_", "-").startswith(
        tuple(e.replace("_", "-") for e in _WIDE_ENCODINGS)
    ):
        return False
    if data.startswith(_WIDE_BOMS):
        return False
    return b"\x00" in data[:BINARY_SNIFF_BYTES]


def compile_exclude(patterns: Sequence[str]) -> GitIgnoreSpec:
    """Gitignore-style spec of the ``history.exclude`` list (bad lines skipped and logged)."""
    lines = [p.strip().replace("\\", "/") for p in patterns]
    return compile_lines([p for p in lines if p and not p.startswith("#")], "history.exclude")


def relative_for_match(path: str, root: str | None) -> str:
    """``path`` relative to ``root`` with ``/``; without a project the path itself without
    drive / leading separators (so ``node_modules/`` still matches below it)."""
    if root is not None:
        rel = rel_under(path, root)
        if rel is not None:
            return rel
    s = path.replace("\\", "/")
    s = re.sub(r"^(?:[A-Za-z]:)?/+", "", s)
    return s


def is_excluded(spec: GitIgnoreSpec, rel: str) -> bool:
    return bool(rel) and spec.match_file(rel)


def skip_reason(
    limits: HistoryLimits,
    *,
    rel: str,
    data: bytes,
    spec: GitIgnoreSpec | None = None,
    encoding: str | None = None,
) -> str | None:
    """Why a snapshot of ``data`` (the file ``rel``, relative to its project) is not taken:
    ``"disabled"``, ``"excluded"``, ``"too_big"``, ``"binary"``; ``None`` = take it."""
    if not limits.enabled:
        return "disabled"
    if spec is None:
        spec = compile_exclude(limits.exclude)
    if is_excluded(spec, rel):
        return "excluded"
    if len(data) > limits.max_file_bytes:
        return "too_big"
    if looks_binary(data, encoding):
        return "binary"
    return None


def count_lines(data: bytes) -> int:
    """Number of lines (a last line without a line break counts)."""
    if not data:
        return 0
    return data.count(b"\n") + (0 if data.endswith(b"\n") else 1)


# ---------------------------------------------------------------------------- pruning


@dataclass(frozen=True, slots=True)
class Row:
    """What :func:`prune_plan` needs to know of an index row."""

    id: int
    key: str  # store_key of the file
    time_ms: int
    blob: str
    stored: int  # bytes the blob takes on disk


def prune_plan(
    rows: Iterable[Row], *, now_ms: int, max_days: int, max_total_bytes: int
) -> list[int]:
    """Ids of the rows to delete. The newest row (greatest ``(time_ms, id)``) of every file
    is never chosen. First every other row older than ``max_days`` (0 = no age limit); then,
    while the bytes of the distinct blobs still referenced exceed ``max_total_bytes``, the
    oldest remaining ones (a blob is counted once however many rows share it: deleting a row
    frees bytes only when it was the blob's last reference)."""
    rows = list(rows)
    newest: dict[str, Row] = {}
    for r in rows:
        cur = newest.get(r.key)
        if cur is None or (r.time_ms, r.id) > (cur.time_ms, cur.id):
            newest[r.key] = r
    protected = {r.id for r in newest.values()}
    drop: list[int] = []
    keep: list[Row] = []
    cutoff = now_ms - max_days * 86_400_000 if max_days > 0 else None
    for r in rows:
        if r.id not in protected and cutoff is not None and r.time_ms < cutoff:
            drop.append(r.id)
        else:
            keep.append(r)
    refs: dict[str, int] = {}
    sizes: dict[str, int] = {}
    for r in keep:
        refs[r.blob] = refs.get(r.blob, 0) + 1
        sizes[r.blob] = r.stored
    total = sum(sizes.values())
    if total > max_total_bytes:
        for r in sorted(
            (r for r in keep if r.id not in protected), key=lambda r: (r.time_ms, r.id)
        ):
            drop.append(r.id)
            refs[r.blob] -= 1
            if refs[r.blob] == 0:
                total -= sizes[r.blob]
            if total <= max_total_bytes:
                break
    return drop


# ---------------------------------------------------------------------------- foreign stores
#
# A store inside a project folder (``.untitled/local/history/``) may come from someone else
# (a copied folder). It is untrusted *data*: nothing in it is executed or applied by itself,
# but every value read from it is checked before it names a file, a path or a codec.

BLOB_NAME = re.compile(r"[0-9a-f]{64}")
MAX_PATH_CHARS = 4096
MAX_REASON_CHARS = 64
MAX_TEXT_CHARS = 256
MAX_META_CHARS = 2048
_EOLS = ("\n", "\r\n", "\r")
#: a foreign version may be as big as ``history.max_file_kb`` allows, but never less than
#: the default limit (lowering the setting does not hide versions recorded before)
FOREIGN_READ_FLOOR = HistoryLimits().max_file_bytes


def foreign_read_limit(max_file_bytes: int) -> int:
    """The most bytes one version of an untrusted (project) store may have to be listed and
    read: ``max(history.max_file_kb, 2048 KiB)`` — what this editor could have written there
    — so a forged row cannot make Compare / Restore inflate, decode and diff hundreds of MB.
    The store's absolute cap (256 MiB) applies on top."""
    return max(int(max_file_bytes), FOREIGN_READ_FLOOR)


def is_blob_name(v: object) -> bool:
    """``v`` is a SHA-256 hex digest (the only thing that may name a blob file)."""
    return isinstance(v, str) and BLOB_NAME.fullmatch(v) is not None


def _is_int(v: object) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


#: the latest time a version may carry (3000-01-01 UTC, ms): every later or negative time is
#: junk (``datetime.fromtimestamp`` fails on it on Windows; it would be "newest" for ever)
MAX_TIME_MS = 32_503_680_000_000


def valid_time(time_ms: object) -> bool:
    """``time_ms`` is an int between the epoch and :data:`MAX_TIME_MS`."""
    return _is_int(time_ms) and 0 <= time_ms <= MAX_TIME_MS  # pyright: ignore[reportOperatorIssue]


def valid_row(rid: object, key: object, time_ms: object, blob: object, stored: object) -> bool:
    """The fields :func:`prune_plan` needs have the right types and ranges (SQLite does not
    enforce column types: a foreign index can hold anything)."""
    return (
        _is_int(rid)
        and isinstance(key, str)
        and valid_time(time_ms)
        and is_blob_name(blob)
        and isinstance(stored, int)
        and stored >= 0
    )


def safe_entry_path(path: object, root: str | None) -> bool:
    r"""A path read from a foreign index may be shown and (on an explicit command) restored
    only when it is a string inside the project ``root``: no ``..``, no NUL, no UNC /
    device spelling, no drive switch, no Windows device names (``core.project_state.
    safe_tab_path``). Its existence is checked and it may be written, so a path that left the
    project would be a way to touch (or connect to) something else."""
    if not isinstance(path, str) or root is None:
        return False
    if not path or len(path) > MAX_PATH_CHARS or "\x00" in path:
        return False
    try:
        if IS_WINDOWS and is_wsl_path(root):
            return _safe_wsl_entry(path, root)
        return safe_tab_path(Path(path), Path(root))
    except ValueError, OSError:
        return False


def _safe_wsl_entry(path: str, root: str) -> bool:
    r"""A project inside WSL (``\\wsl.localhost\<distro>\...``): the store writes every path
    in the canonical spelling (:func:`display_path`). Only that spelling is accepted —
    ``\\wsl$\``, ``\\?\UNC\...``, ``..`` or any other UNC / device form is refused — and it
    must be in the root's distribution, below the root's Linux path, every part a name
    Windows can open (:func:`~untitled3000.core.paths.safe_parts`)."""
    if not is_wsl_path(path) or display_path(path) != path:
        return False
    rel = rel_under(path, root)
    return rel is not None and safe_parts(rel, windows=True) is not None


def sanitize_encoding_info(info: object) -> dict[str, Any] | None:
    """The part of a foreign ``encoding_info`` the UI uses: ``encoding`` (a text codec
    name), ``bom`` (bool) and ``eol`` (one of the three line endings); anything else is
    dropped. ``None`` when nothing is left."""
    if not isinstance(info, Mapping):
        return None
    out: dict[str, Any] = {}
    enc = info.get("encoding")
    if isinstance(enc, str) and 0 < len(enc) <= 40:
        try:
            b"x".decode(enc)  # LookupError for a name that is no text codec (rot13, hex ...)
            out["encoding"] = enc
        except LookupError, ValueError, TypeError:
            pass
    if isinstance(info.get("bom"), bool):
        out["bom"] = info["bom"]
    if info.get("eol") in _EOLS:
        out["eol"] = info["eol"]
    return out or None


class Timed(Protocol):
    @property
    def time_ms(self) -> int: ...
    @property
    def blob(self) -> str: ...


def merge_newest_first[T: Timed](lists: Sequence[Sequence[T]]) -> list[T]:
    """Versions of one file kept in several stores (each list newest first, the most
    authoritative store first), merged newest first. The order inside a list is kept; an
    entry of a later list with the same time and content as one of an earlier list is the
    same version recorded twice and is dropped."""
    seen: set[tuple[int, str]] = set()
    out: list[T] = []
    for items in lists:
        mine = {(e.time_ms, e.blob) for e in items}
        out.extend(e for e in items if (e.time_ms, e.blob) not in seen)
        seen |= mine
    out.sort(key=lambda e: -e.time_ms)  # stable: equal times keep the store order
    return out
