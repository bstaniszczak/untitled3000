"""Plain data for find in files (safe to hand to the GUI thread via ``Dispatcher.post``)."""

from __future__ import annotations

import codecs
import os
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

from untitled3000.core.file_index import FileIndex, from_rel, normalize_root
from untitled3000.core.ignore import IgnoreRules

MAX_PREVIEW_CHARS = 2000  # longer lines (minified files) are cut to a window around the match
PREVIEW_LEAD = 200  # chars kept before the first submatch in a cut line


class SearchError(ValueError):
    """Invalid query (bad regex, empty pattern) or a backend failure without results."""


def normalize_globs(globs: Sequence[str]) -> tuple[str, ...]:
    """Glob list from the UI: ``\\`` → ``/``; a trailing ``/`` means "everything inside"
    (``src/`` → ``src/**``), which ripgrep would otherwise match against nothing."""
    out: list[str] = []
    for g in globs:
        g = g.strip().replace("\\", "/")
        if not g:
            continue
        if g.endswith("/"):
            g += "**"
        out.append(g)
    return tuple(out)


@dataclass(frozen=True, slots=True)
class SearchQuery:
    pattern: str
    regex: bool = False
    case_sensitive: bool = False
    whole_word: bool = False
    include: tuple[str, ...] = ()  # gitignore-style globs relative to each root; any must match
    exclude: tuple[str, ...] = ()  # gitignore-style globs; matching files/dirs are skipped
    max_results: int = 20_000  # matching *lines* over all roots; the search stops there
    max_filesize: int = 20 * 1024 * 1024  # bytes; larger files are skipped
    context: int = 0  # context lines before/after each match (LineMatch.is_context)

    def __post_init__(self) -> None:
        object.__setattr__(self, "include", normalize_globs(self.include))
        object.__setattr__(self, "exclude", normalize_globs(self.exclude))

    def python_regex(self, *, multiline: bool = False) -> re.Pattern[str]:
        """The query as a Python regex (fallback backend). Raises :class:`SearchError`."""
        if not self.pattern:
            raise SearchError("empty search pattern")
        body = self.pattern if self.regex else re.escape(self.pattern)
        if self.whole_word:
            body = rf"(?<!\w)(?:{body})(?!\w)"
        try:
            flags = (0 if self.case_sensitive else re.IGNORECASE) | (re.M if multiline else 0)
            return re.compile(body, flags)
        except re.error as e:
            raise SearchError(f"invalid regular expression: {e}") from e


@dataclass(frozen=True, slots=True)
class SubMatch:
    """A match inside one line. ``start``/``end`` index the full line as a ``str``;
    ``byte_start``/``byte_end`` are UTF-8 byte offsets of the same span (= Scintilla column
    offsets once the file is loaded into the editor)."""

    start: int
    end: int
    byte_start: int
    byte_end: int


@dataclass(frozen=True, slots=True)
class LineMatch:
    root: str  # normalised root the search ran in
    rel: str  # root-relative path, ``/`` separators
    line: int  # 1-based
    text: str  # the line without its terminator (a window of it if very long)
    submatches: tuple[SubMatch, ...] = ()
    text_offset: int = 0  # char offset of ``text[0]`` in the full line (non-zero if cut)
    is_context: bool = False  # a context line around a match (no submatches)

    @property
    def path(self) -> str:
        return os.path.join(self.root, *self.rel.split("/"))


@dataclass(slots=True)
class SearchSummary:
    backend: str = ""  # "rg" / "python" (several roots may mix)
    files_searched: int | None = None  # None when unknown (rg killed early)
    files_matched: int = 0
    lines_matched: int = 0
    submatches: int = 0
    truncated: bool = False  # stopped at max_results
    elapsed: float = 0.0
    errors: list[str] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class SearchScope:
    """One root to search. ``files`` (root-relative, e.g. from a :class:`FileIndex`) lets the
    Python fallback skip the directory walk; rg always walks itself."""

    root: str
    rules: IgnoreRules
    files: Sequence[str] | None = None

    @classmethod
    def for_root(cls, root: str | os.PathLike[str], excludes: Sequence[str] = ()) -> SearchScope:
        r = normalize_root(root)
        return cls(r, IgnoreRules.for_root(r, excludes))

    @classmethod
    def from_index(cls, index: FileIndex) -> SearchScope:
        return cls(index.root, index.rules, index.paths() if index.ready else None)

    def abspath(self, rel: str) -> str:
        return str(from_rel(self.root, rel))


def make_line(
    root: str,
    rel: str,
    line_no: int,
    text: str,
    spans: Sequence[tuple[int, int]],
    *,
    is_context: bool = False,
) -> LineMatch:
    """Build a :class:`LineMatch` from char spans in the full ``text`` (terminator stripped)."""
    if text.isascii():
        subs = tuple(SubMatch(s, e, s, e) for s, e in spans)
    else:
        byte_at = _byte_offsets(text, (p for span in spans for p in span))
        subs = tuple(SubMatch(s, e, byte_at[s], byte_at[e]) for s, e in spans)
    offset = 0
    if len(text) > MAX_PREVIEW_CHARS:
        first = spans[0][0] if spans else 0
        offset = max(0, min(first - PREVIEW_LEAD, len(text) - MAX_PREVIEW_CHARS))
        text = text[offset : offset + MAX_PREVIEW_CHARS]
    return LineMatch(root, rel, line_no, text, subs, offset, is_context)


def _byte_offsets(text: str, offsets: Iterable[int]) -> dict[int, int]:
    """Char offsets into ``text`` → UTF-8 byte offsets, in one pass over the sorted offsets
    (per offset from the start was O(line length * matches): seconds on a minified line)."""
    out: dict[int, int] = {}
    prev_c = prev_b = 0
    for c in sorted(set(offsets)):
        at = min(max(c, 0), len(text))
        prev_b += len(text[prev_c:at].encode("utf-8", "surrogatepass"))
        prev_c = at
        out[c] = prev_b
    return out


def char_offsets(raw: bytes, offsets: Iterable[int], encoding: str = "utf-8") -> dict[int, int]:
    """Byte offsets into ``raw`` → char offsets in ``raw`` decoded (``errors="replace"``), in one
    pass over the sorted offsets. An offset inside a multi-byte character counts that character
    (as decoding the bytes before it would: one replacement character)."""
    dec = codecs.getincrementaldecoder(encoding)("replace")
    out: dict[int, int] = {}
    prev_b = chars = 0
    for b in sorted(set(offsets)):
        at = min(max(b, 0), len(raw))
        if at > prev_b:
            chars += len(dec.decode(raw[prev_b:at]))
            prev_b = at
        out[b] = chars + (1 if dec.getstate()[0] else 0)
    return out


def strip_eol(s: str) -> str:
    if s.endswith("\n"):
        s = s[:-1]
    if s.endswith("\r"):
        s = s[:-1]
    return s
