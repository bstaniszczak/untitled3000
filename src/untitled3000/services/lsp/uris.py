"""``file:`` URIs ↔ paths, and a comparison key that survives the servers' URI spellings.

Servers do not echo URIs byte-for-byte: VS Code style ``file:///d%3A/x.py`` vs Python's
``file:///D:/x.py``, case differences of the drive letter, … :func:`uri_key` maps all of
them to one key (``core.paths.path_key`` of the path, case-folded on Windows).
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from urllib.parse import unquote, urlsplit

from untitled3000.core.paths import normalize_path, path_key

_DRIVE = re.compile(r"^/[A-Za-z]:")
IS_WINDOWS = os.name == "nt"


def path_to_uri(path: str | os.PathLike[str]) -> str:
    return normalize_path(path).as_uri()


def uri_to_path(uri: str) -> Path | None:
    """Local path of a ``file:`` URI (UNC for ``file://host/…``); ``None`` for other schemes."""
    parts = urlsplit(uri)
    if parts.scheme.lower() != "file":
        return None
    path = unquote(parts.path)
    host = parts.netloc
    if host and host.lower() != "localhost":
        return Path(f"//{host}{path}")
    if IS_WINDOWS and _DRIVE.match(path):
        path = path[1:]
    return Path(path)


def uri_key(uri: str) -> str:
    path = uri_to_path(uri)
    return path_key(path) if path is not None else uri


def name_of(path: Path) -> str:
    return path.name or str(path)
