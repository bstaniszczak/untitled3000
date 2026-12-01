"""In-buffer find/replace (pure). Searches the decoded text (full Unicode semantics for
``\\w``, ``\\b`` and case folding — Polish letters included) and reports UTF-8 *byte* offsets,
which is what Scintilla uses.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

MAX_MATCHES = 100_000  # find / highlight; Replace All has no limit


class FindError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class FindQuery:
    pattern: str
    regex: bool = False
    case_sensitive: bool = False
    whole_word: bool = False

    def compile(self) -> re.Pattern[str]:
        if not self.pattern:
            raise FindError("empty pattern")
        body = self.pattern if self.regex else re.escape(self.pattern)
        if self.whole_word:
            body = rf"(?<!\w)(?:{body})(?!\w)"
        flags = re.MULTILINE
        if not self.case_sensitive:
            flags |= re.IGNORECASE
        try:
            return re.compile(body, flags)
        except re.error as e:
            raise FindError(f"invalid regular expression: {e}") from None


@dataclass(frozen=True, slots=True)
class Match:
    start: int  # byte offsets
    end: int
    groups: tuple[str | None, ...] = ()
    text: str = ""
    # the regex match itself (search context: lookarounds, named groups) for replacements
    re_match: re.Match[str] | None = field(default=None, compare=False, repr=False)


def find_all(
    text: str,
    query: FindQuery,
    *,
    start: int = 0,
    end: int | None = None,
    limit: int | None = MAX_MATCHES,
) -> list[Match]:
    """All matches in ``text``; ``start``/``end`` are *byte* offsets restricting the range.
    ``limit``: stop after that many matches (``None``: all of them)."""
    rx = query.compile()
    data = text.encode("utf-8")
    end_b = len(data) if end is None else min(end, len(data))
    # translate the byte range to a character range
    c_start = len(data[:start].decode("utf-8", errors="ignore"))
    c_end = len(data[:end_b].decode("utf-8", errors="ignore"))
    out: list[Match] = []
    prev_c, prev_b = c_start, start
    for m in rx.finditer(text, c_start, c_end):
        if m.start() == m.end() and query.regex and m.start() == prev_c and out:
            continue  # skip repeated empty matches at the same spot
        s_b = prev_b + len(text[prev_c : m.start()].encode("utf-8"))
        e_b = s_b + len(m.group(0).encode("utf-8"))
        out.append(Match(s_b, e_b, m.groups(), m.group(0), m))
        prev_c, prev_b = m.end(), e_b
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
    except (IndexError, re.error) as e:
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
    text: str, query: FindQuery, template: str, *, start: int = 0, end: int | None = None
) -> list[tuple[Match, str]]:
    """``(match, replacement)`` pairs for *every* match (apply them in reverse order)."""
    return [
        (m, expand_replacement(query, m, template))
        for m in find_all(text, query, start=start, end=end, limit=None)
    ]
