"""Small helpers for app-owned state files: atomic writes and tolerant JSON loading.

* :func:`atomic_write_bytes` writes a unique temp file in the target directory, fsyncs it and
  ``os.replace``-s it over the target, so readers see either the old or the new file, never a
  torn one. On Windows ``os.replace`` fails with ``PermissionError`` while another process
  (indexer, antivirus, a second editor instance) has the target open without
  ``FILE_SHARE_DELETE`` — it is retried briefly before giving up.
* :func:`load_json` never raises for unreadable/corrupt files: a corrupt file is moved aside to
  ``<name>.bak`` (so the next save does not destroy the evidence) and ``None`` is returned.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import tempfile
import time
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

TMP_SUFFIX = ".u3k-tmp"
_REPLACE_RETRIES = 5
_REPLACE_DELAY = 0.02


def atomic_write_bytes(path: Path, data: bytes, *, fsync: bool = True) -> None:
    """Replace ``path`` with ``data`` atomically (parent directories are created)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=TMP_SUFFIX, dir=path.parent)
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            if fsync:
                os.fsync(f.fileno())
        _replace_with_retry(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise


def _replace_with_retry(src: Path, dst: Path) -> None:
    for attempt in range(_REPLACE_RETRIES):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt == _REPLACE_RETRIES - 1:
                raise
            time.sleep(_REPLACE_DELAY * (attempt + 1))


def atomic_write_text(path: Path, text: str, *, fsync: bool = True) -> None:
    atomic_write_bytes(path, text.encode("utf-8", errors="surrogatepass"), fsync=fsync)


def atomic_write_json(path: Path, value: Any, *, fsync: bool = True) -> None:
    text = json.dumps(value, indent=2, ensure_ascii=False) + "\n"
    atomic_write_text(path, text, fsync=fsync)


def load_json(path: Path) -> Any | None:
    """Parsed JSON, or ``None`` if the file is missing, unreadable or corrupt (moved to .bak)."""
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return None
    except OSError as e:
        log.warning("cannot read %s: %s", path, e)
        return None
    try:
        return json.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        quarantine(path, f"corrupt JSON ({e})")
        return None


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
