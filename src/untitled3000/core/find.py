"""In-buffer find/replace (pure). Searches the decoded text (full Unicode semantics for
``\\w``, ``\\b`` and case folding — Polish letters included) and reports UTF-8 *byte* offsets,
which is what Scintilla uses.

* **Time budget:** the pattern runs in the ``regex`` engine (``regex.V0`` = Python's ``re``
  syntax and behaviour) with a timeout, so a pattern that backtracks catastrophically raises
  :class:`FindTimeout` instead of freezing the caller. The timeout bounds one search step,
  not the whole run: thousands of quick matches are fine.
"""

from __future__ import annotations

import re
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

MAX_MATCHES = 100_000  # find / highlight; Replace All has no limit
STEP_TIMEOUT = 1.0  # seconds one search step may take before the pattern counts as too slow
_CHUNK = 2000  # matches per regex run before it is restarted with a fresh timeout


class FindError(ValueError):
    pass


class FindTimeout(FindError):
    """The pattern took too long (catastrophic backtracking, or the time budget ran out)."""


def _regex() -> Any:
    import regex  # third-party ``regex``: timeouts (imported on the first search)

    return regex


@dataclass(frozen=True, slots=True)
class FindQuery:
    pattern: str
    regex: bool = False
    case_sensitive: bool = False
    whole_word: bool = False

    def compile(self) -> Any:
        """The query as a compiled ``regex`` pattern (Python ``re`` syntax)."""
        if not self.pattern:
            raise FindError("empty pattern")
        rx = _regex()
        body = self.pattern if self.regex else rx.escape(self.pattern)
        if self.whole_word:
            body = rf"(?<!\w)(?:{body})(?!\w)"
        flags = rx.MULTILINE | rx.V0
        if not self.case_sensitive:
            flags |= rx.IGNORECASE
        try:
            return rx.compile(body, flags)
        except (rx.error, ValueError, OverflowError, RecursionError) as e:
            raise FindError(f"invalid regular expression: {e}") from None


@dataclass(frozen=True, slots=True)
class Match:
    start: int  # byte offsets
    end: int
    groups: tuple[str | None, ...] = ()
    text: str = ""
    # the regex match itself (search context: lookarounds, named groups) for replacements
    re_match: Any = field(default=None, compare=False, repr=False)


def _matches(
    rx: Any, text: str, pos: int, endpos: int, *, timeout: float, deadline: float | None
) -> Iterator[Any]:
    """``rx.finditer`` with a time budget: each run gets ``timeout`` seconds (and never more
    than is left until ``deadline``) and is restarted after a chunk of matches — at the end
    of a non-empty match, where a fresh run continues exactly like the old one would."""
    while True:
        budget = timeout
        if deadline is not None:
            budget = min(budget, deadline - time.monotonic())
            if budget <= 0:
                raise FindTimeout("search took too long")
        started = time.monotonic()
        restart = None
        try:
            for n, m in enumerate(rx.finditer(text, pos, endpos, timeout=budget), 1):
                yield m
                if m.end() > m.start() and (n >= _CHUNK or time.monotonic() - started > budget / 4):
                    restart = m.end()
                    break
        except TimeoutError:
            raise FindTimeout("regular expression took too long") from None
        if restart is None:
            return
        pos = restart


def find_all(
    text: str,
    query: FindQuery,
    *,
    start: int = 0,
    end: int | None = None,
    limit: int | None = MAX_MATCHES,
    timeout: float = STEP_TIMEOUT,
    deadline: float | None = None,
) -> list[Match]:
    """All matches in ``text``; ``start``/``end`` are *byte* offsets restricting the range.

    ``limit``: stop after that many matches (``None``: all of them). ``deadline``: a
    ``time.monotonic()`` time after which the search gives up with :class:`FindTimeout`.
    """
    rx = query.compile()
    ascii_text = text.isascii()
    if ascii_text:
        c_start = min(start, len(text))
        c_end = len(text) if end is None else min(end, len(text))
        start = c_start
    else:
        data = text.encode("utf-8")
        end_b = len(data) if end is None else min(end, len(data))
        # translate the byte range to a character range
        c_start = len(data[:start].decode("utf-8", errors="ignore")) if start else 0
        c_end = len(data[:end_b].decode("utf-8", errors="ignore")) if end is not None else len(text)
    out: list[Match] = []
    prev_c, prev_b = c_start, start
    for m in _matches(rx, text, c_start, c_end, timeout=timeout, deadline=deadline):
        ms, me = m.span()
        if ms == me and query.regex and ms == prev_c and out:
            continue  # skip repeated empty matches at the same spot
        mtext = m.group(0)
        if ascii_text:
            s_b, e_b = ms, me
        else:
            s_b = prev_b + len(text[prev_c:ms].encode("utf-8"))
            e_b = s_b + len(mtext.encode("utf-8"))
        out.append(Match(s_b, e_b, m.groups(), mtext, m))
        prev_c, prev_b = me, e_b
        if limit is not None and len(out) >= limit:
            break
    return out


def next_match(
    matches: list[Match], pos: int, *, forward: bool = True, wrap: bool = True
) -> Match | None:
    """The first match starting after ``pos`` (forward) / ending before ``pos`` (backward)."""
    if not matches:
        return None
    if forward:
        for m in matches:
            if (m.start >= pos and m.end > pos) or m.start > pos:
                return m
        return matches[0] if wrap else None
    for m in reversed(matches):
        if m.end <= pos and m.start < pos:
            return m
    return matches[-1] if wrap else None


_DOLLAR_GROUP = re.compile(r"\$(\d+|\{\w+\})")


def expand_replacement(query: FindQuery, m: Match, template: str) -> str:
    """Replacement text for one match. Regex mode supports ``\\1``/``\\g<name>`` (Python)
    and ``$1``/``${name}``; literal mode inserts ``template`` as-is."""
    if not query.regex:
        return template
    # the match from the search itself: re-matching only its text loses the context that
    # lookarounds see, and with it which groups took part
    real = m.re_match
    if real is None:
        rx = query.compile()
        real = rx.fullmatch(m.text) if m.text else None
    py_template = _DOLLAR_GROUP.sub(lambda g: "\\g<" + g.group(1).strip("{}") + ">", template)
    if real is None:
        try:
            return re.sub(r"\\g<(\w+)>|\\(\d+)", lambda g: _group(m, g), py_template)
        except (IndexError, re.error) as e:
            raise FindError(f"bad replacement: {e}") from None
    try:
        return real.expand(py_template)
    except (IndexError, ValueError, _regex().error) as e:
        raise FindError(f"bad replacement: {e}") from None


def _group(m: Match, g: re.Match[str]) -> str:
    idx = g.group(1) or g.group(2)
    if idx is None or not idx.isdigit():
        return ""
    n = int(idx)
    if n == 0:
        return m.text
    return m.groups[n - 1] or ""


def replace_all(
    text: str,
    query: FindQuery,
    template: str,
    *,
    start: int = 0,
    end: int | None = None,
    timeout: float = STEP_TIMEOUT,
) -> list[tuple[Match, str]]:
    """``(match, replacement)`` pairs for *every* match (apply them in reverse order)."""
    return [
        (m, expand_replacement(query, m, template))
        for m in find_all(text, query, start=start, end=end, limit=None, timeout=timeout)
    ]
