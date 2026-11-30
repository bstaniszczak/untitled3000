"""LSP glob patterns (``workspace/didChangeWatchedFiles`` watchers): the patterns of
``core/globs.py``, matched case-insensitively on Windows."""

from __future__ import annotations

import os

from untitled3000.core import globs

_CASE_SENSITIVE = os.name != "nt"


def glob_match(pattern: str, path: str) -> bool:
    """Whether ``path`` (``/`` or ``\\`` separated) matches ``pattern`` as a whole."""
    return globs.glob_match(pattern, path, case_sensitive=_CASE_SENSITIVE)
