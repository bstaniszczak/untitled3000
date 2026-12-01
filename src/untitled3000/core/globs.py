"""Glob patterns → compiled regexes (pure): language servers' file watchers
(``workspace/didChangeWatchedFiles``, ``services/lsp/globs.py``) and the file selectors of
plugin providers (``core/providers.py``).

Syntax (LSP 3.17 ``Pattern``): ``*`` any characters inside one path segment, ``?`` one such
character, ``**`` any number of segments (including none), ``{a,b}`` alternatives (may
nest), ``[a-z]`` / ``[!a-z]`` character classes. Paths are matched with ``/`` separators;
``case_sensitive=False`` ignores case (the editor passes it on Windows).
"""

from __future__ import annotations

import re
from functools import lru_cache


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
def compile_glob(pattern: str, *, case_sensitive: bool = True) -> re.Pattern[str]:
    flags = 0 if case_sensitive else re.IGNORECASE
    try:
        return re.compile(_translate(pattern.replace("\\", "/")), flags)
    except re.PatternError, RecursionError:
        # a bad character class ("[z-a]"), absurd nesting: the pattern then means its own text
        return re.compile(re.escape(pattern.replace("\\", "/")), flags)


def glob_match(pattern: str, path: str, *, case_sensitive: bool = True) -> bool:
    """Whether ``path`` (``/`` or ``\\`` separated) matches ``pattern`` as a whole."""
    return (
        compile_glob(pattern, case_sensitive=case_sensitive).fullmatch(path.replace("\\", "/"))
        is not None
    )
