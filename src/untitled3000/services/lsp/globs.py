"""LSP glob patterns (``workspace/didChangeWatchedFiles`` watchers) → compiled regexes.

Syntax (LSP 3.17 ``Pattern``): ``*`` any characters inside one path segment, ``?`` one such
character, ``**`` any number of segments (including none), ``{a,b}`` alternatives (may
nest), ``[a-z]`` / ``[!a-z]`` character classes. Paths are matched with ``/`` separators;
on Windows case-insensitively.
"""

from __future__ import annotations

import os
import re
from functools import lru_cache

_FLAGS = re.IGNORECASE if os.name == "nt" else 0


def _translate(pat: str) -> str:
    out: list[str] = []
    i, n = 0, len(pat)
    while i < n:
        c = pat[i]
        if c == "*":
            if pat.startswith("**", i):
                i += 2
                if i < n and pat[i] == "/":
                    out.append("(?:.*/)?")
                    i += 1
                else:
                    out.append(".*")
                continue
            out.append("[^/]*")
        elif c == "?":
            out.append("[^/]")
        elif c == "[":
            j = pat.find("]", i + 2 if pat.startswith("[!", i) else i + 1)
            if j < 0:
                out.append(re.escape(c))
            else:
                body = pat[i + 1 : j]
                if body.startswith("!"):
                    body = "^" + body[1:]
                out.append("[" + body.replace("\\", "\\\\") + "]")
                i = j
        elif c == "{":
            j, alts = _alternatives(pat, i)
            if j < 0:
                out.append(re.escape(c))
            else:
                out.append("(?:" + "|".join(_translate(a) for a in alts) + ")")
                i = j
        else:
            out.append(re.escape(c))
        i += 1
    return "".join(out)


def _alternatives(pat: str, start: int) -> tuple[int, list[str]]:
    """Index of the ``}`` closing the group at ``start`` and its top-level alternatives."""
    depth = 0
    alts: list[str] = []
    cur = start + 1
    for j in range(start, len(pat)):
        ch = pat[j]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                alts.append(pat[cur:j])
                return j, alts
        elif ch == "," and depth == 1:
            alts.append(pat[cur:j])
            cur = j + 1
    return -1, []


@lru_cache(maxsize=256)
def compile_glob(pattern: str) -> re.Pattern[str]:
    return re.compile(_translate(pattern.replace("\\", "/")), _FLAGS)


def glob_match(pattern: str, path: str) -> bool:
    """Whether ``path`` (``/`` or ``\\`` separated) matches ``pattern`` as a whole."""
    return compile_glob(pattern).fullmatch(path.replace("\\", "/")) is not None
