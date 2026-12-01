"""LSP glob patterns (``workspace/didChangeWatchedFiles`` watchers): the patterns of
``core/globs.py``, matched case-insensitively on Windows."""

from __future__ import annotations

import logging
import os
import re

from untitled3000.core import globs

log = logging.getLogger(__name__)

_CASE_SENSITIVE = os.name != "nt"
_bad: set[str] = set()  # patterns already reported


def glob_match(pattern: str, path: str) -> bool:
    """Whether ``path`` (``/`` or ``\\`` separated) matches ``pattern`` as a whole. A
    pattern that cannot be compiled (a server's odd character class) matches nothing."""
    try:
        return globs.glob_match(pattern, path, case_sensitive=_CASE_SENSITIVE)
    except (re.error, RecursionError) as e:
        if pattern not in _bad:
            _bad.add(pattern)
            log.warning("LSP: ignoring the glob pattern %r: %s", pattern, e)
        return False
