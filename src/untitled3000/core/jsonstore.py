"""Small helpers for app-owned state files: atomic writes and tolerant JSON loading.

* :func:`atomic_write_bytes` writes a unique temp file in the target directory, fsyncs it and
  ``os.replace``-s it over the target, so readers see either the old or the new file, never a
  torn one (:mod:`~untitled3000.core.safe_write`). On Windows ``os.replace`` fails with
  ``PermissionError`` while another process (indexer, antivirus, a second editor instance)
  has the target open without ``FILE_SHARE_DELETE`` — it is retried briefly before giving
  up. App state is private (new files ``0o600``); ``user_file=True`` is for files the user
  owns (``settings.jsonc`` kept in a dotfiles repo): a symlink stays a link to the written
  file and the file keeps its permission bits.
* :func:`load_json` never raises for unreadable/corrupt files (whatever they contain): a
  corrupt file is moved aside to ``<name>.bak`` (so the next save does not destroy the
  evidence) and ``None`` is returned. Callers reading files someone else may have written
  cap the size and the nesting (``max_bytes`` / ``max_depth``).
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from untitled3000.core.safe_write import TMP_SUFFIX, atomic_write

log = logging.getLogger(__name__)

__all__ = [
    "TMP_SUFFIX",
    "atomic_write_bytes",
    "atomic_write_json",
    "atomic_write_text",
    "load_json",
    "quarantine",
    "remove_stale_temp_files",
    "too_deep",
]


def atomic_write_bytes(
    path: Path, data: bytes, *, fsync: bool = True, user_file: bool = False
) -> None:
    """Replace ``path`` with ``data`` atomically (parent directories are created).

    ``user_file``: a symlink at ``path`` is followed (the link stays a link), an existing
    file keeps its permission bits and a new one gets the usual umask mode. Otherwise (app
    state) the file is private (``0o600``) and replaces whatever is at ``path``."""
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(
        path,
        data,
        fsync=fsync,
        private=not user_file,
        follow_links=user_file,
        keep_mode=user_file,
    )


def atomic_write_text(
    path: Path, text: str, *, fsync: bool = True, user_file: bool = False
) -> None:
    data = text.encode("utf-8", errors="surrogatepass")
    atomic_write_bytes(path, data, fsync=fsync, user_file=user_file)


def atomic_write_json(path: Path, value: Any, *, fsync: bool = True) -> None:
    text = json.dumps(value, indent=2, ensure_ascii=False) + "\n"
    atomic_write_text(path, text, fsync=fsync)


def load_json(
    path: Path,
    *,
    max_bytes: int | None = None,
    max_depth: int | None = None,
    on_bad: Callable[[Path, str], object] | None = None,
) -> Any | None:
    """Parsed JSON, or ``None`` if the file is missing, unreadable or bad. Never raises for
    any file content: invalid UTF-8 / JSON, an integer literal beyond Python's digit limit,
    nesting too deep for the parser, more than ``max_bytes`` (only that much is read) or
    nesting deeper than ``max_depth`` all count as bad. A bad file goes to ``on_bad(path,
    reason)`` — default :func:`quarantine` (moved to ``.bak``)."""
    try:
        with path.open("rb") as f:
            data = f.read() if max_bytes is None else f.read(max_bytes + 1)
    except FileNotFoundError:
        return None
    except OSError as e:
        log.warning("cannot read %s: %s", path, e)
        return None
    bad = on_bad if on_bad is not None else quarantine
    if max_bytes is not None and len(data) > max_bytes:
        bad(path, f"larger than {max_bytes} bytes")
        return None
    try:
        value = json.loads(data.decode("utf-8-sig"))
    except (ValueError, RecursionError) as e:  # UnicodeDecodeError, JSONDecodeError: ValueError
        bad(path, f"corrupt JSON ({type(e).__name__}: {str(e)[:200]})")
        return None
    if max_depth is not None and too_deep(value, max_depth):
        bad(path, f"nested deeper than {max_depth} levels")
        return None
    return value


def too_deep(value: Any, limit: int) -> bool:
    """``value`` (parsed JSON) nests lists / objects more than ``limit`` levels deep.
    Iterative: any depth is fine for the check itself."""
    stack: list[tuple[Any, int]] = [(value, 1)]
    while stack:
        v, depth = stack.pop()
        if isinstance(v, dict):
            children: Any = v.values()  # pyright: ignore[reportUnknownMemberType]
        elif isinstance(v, list):
            children = v
        else:
            continue
        if depth > limit:
            return True
        stack.extend((c, depth + 1) for c in children)  # pyright: ignore[reportUnknownVariableType]
    return False


def quarantine(path: Path, reason: str) -> Path | None:
    """Move a bad state file to ``<name>.bak`` (replacing an older backup). Never raises."""
    bak = path.with_name(path.name + ".bak")
    try:
        os.replace(path, bak)
    except OSError as e:
        log.error("%s: %s; could not move it to %s: %s", path, reason, bak.name, e)
        return None
    log.warning("%s: %s; moved to %s", path, reason, bak.name)
    return bak


def remove_stale_temp_files(directory: Path, *, min_age_s: float = 0.0) -> int:
    """Delete leftover ``*.u3k-tmp`` files (from a crash mid-write). Returns how many.

    ``min_age_s``: only files not modified for that long — in a folder another process
    may write to, a younger temp file can be that process's write in progress."""
    n = 0
    try:
        entries = list(directory.iterdir())
    except OSError:
        return 0
    cutoff = time.time() - min_age_s
    for p in entries:
        if p.name.endswith(TMP_SUFFIX):
            with contextlib.suppress(OSError):
                if min_age_s > 0 and p.stat().st_mtime > cutoff:
                    continue
                p.unlink()
                n += 1
    return n
