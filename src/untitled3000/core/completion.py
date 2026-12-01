"""Completion: LSP items → models, client-side filtering while typing, snippet → plain text.

Positions are UTF-8 ``(line, byte col)``; ``line_text`` arguments are the caret line's text.

* :func:`word_prefix` / :func:`word_range` — identifier characters (Unicode letters and
  digits, ``_``) before / around the caret.
* :func:`completion_list_from_lsp` — ``CompletionItem[]`` or ``CompletionList`` (with
  ``itemDefaults``: ``editRange`` — a ``Range`` or ``{insert, replace}`` —, ``insertTextFormat``,
  ``commitCharacters``; ``textEditText`` is used with a default range) → :class:`CompletionList`
  of :class:`CompletionItem`.
* :class:`CompletionFilter` (keep one per open popup; :func:`filter_completions` is the
  one-shot form) — while the user keeps typing: each item's filter word is the text from its
  edit range's start to the caret (else the word prefix), fuzzy-matched (:mod:`core.fuzzy`)
  against ``filterText`` (or the label); ranked by score, then ``sortText``, label, server
  order; highlight positions refer to the label; the first ``preselect`` item among the
  results is the initial selection; ``is_incomplete`` → :attr:`FilterResult.rerequest` (ask
  the server again on the next keystroke instead of only filtering). Cut to ``limit``
  (default 50).
* :func:`completion_edit` — the edit to perform for an item: range (``textEdit`` /
  ``InsertReplaceEdit`` in insert or replace mode / the word prefix; given the caret line's
  length when the list was asked for, the range's end moves by what was typed or deleted
  since — else a range ending before the caret on the caret line is extended to it), plain
  text (snippets
  expanded), caret and first-placeholder selection as UTF-8 byte offsets into the text, and
  ``additionalTextEdits`` (apply with :mod:`core.text_edits`).
* :func:`expand_snippet` — LSP/TextMate snippet → :class:`Snippet`: ``$1``, ``${1}``,
  ``${1:placeholder}`` (nested; placeholder text kept), ``${1|a,b|}`` (first choice),
  variables (``$TM_SELECTED_TEXT`` … → given value or empty; ``${VAR:default}`` → default),
  mirrors (``${1:x} … $1`` repeats ``x``),
  transforms (dropped), escapes ``\\$ \\} \\\\`` (and ``\\, \\|`` in choices). The caret goes to
  the lowest tabstop ≥ 1 (its placeholder selected), else ``$0``, else the end. Tabstop
  navigation is out of scope; all tabstops are reported for a later implementation.
* :func:`kind_label` — ``CompletionItemKind`` → short label / icon key.
"""

from __future__ import annotations

import heapq
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import IntEnum
from typing import Any, Literal

from untitled3000.core.fuzzy import Prepared, fold_case, match_prepared, prepare
from untitled3000.core.markup import to_plain_text
from untitled3000.core.text_edits import TextEdit, text_edits_from_lsp
from untitled3000.core.textpos import Pos, Span, span_from_lsp


class CompletionItemKind(IntEnum):
    TEXT = 1
    METHOD = 2
    FUNCTION = 3
    CONSTRUCTOR = 4
    FIELD = 5
    VARIABLE = 6
    CLASS = 7
    INTERFACE = 8
    MODULE = 9
    PROPERTY = 10
    UNIT = 11
    VALUE = 12
    ENUM = 13
    KEYWORD = 14
    SNIPPET = 15
    COLOR = 16
    FILE = 17
    REFERENCE = 18
    FOLDER = 19
    ENUM_MEMBER = 20
    CONSTANT = 21
    STRUCT = 22
    EVENT = 23
    OPERATOR = 24
    TYPE_PARAMETER = 25


_KIND_LABELS = {k.value: k.name.lower() for k in CompletionItemKind}

INSERT_TEXT_FORMAT_SNIPPET = 2
COMPLETION_TAG_DEPRECATED = 1


def kind_label(kind: int | None) -> str:
    """Short label / icon key (``"method"``, ``"enum_member"``, …; ``"text"`` when unknown)."""
    return _KIND_LABELS.get(kind or 0, "text")


# -- words -----------------------------------------------------------------------------------


def is_word_char(c: str) -> bool:
    return c.isalnum() or c == "_"


def word_prefix(line_text: str, col: int) -> tuple[int, str]:
    """``(start_col, prefix)``: identifier characters right before byte column ``col``."""
    data = line_text.encode("utf-8")
    col = max(0, min(col, len(data)))
    before = data[:col].decode("utf-8", errors="ignore")
    i = len(before)
    while i > 0 and is_word_char(before[i - 1]):
        i -= 1
    prefix = before[i:]
    return col - len(prefix.encode("utf-8")), prefix


def word_range(line_text: str, col: int) -> tuple[int, int]:
    """``(start_col, end_col)`` of the identifier around byte column ``col``."""
    start, _ = word_prefix(line_text, col)
    data = line_text.encode("utf-8")
    col = max(0, min(col, len(data)))
    after = data[col:].decode("utf-8", errors="ignore")
    j = 0
    while j < len(after) and is_word_char(after[j]):
        j += 1
    return start, col + len(after[:j].encode("utf-8"))


# -- items -----------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CompletionItem:
    label: str
    kind: int | None = None
    detail: str = ""
    label_detail: str = ""  # labelDetails.detail (e.g. a signature, shown right after label)
    label_description: str = ""  # labelDetails.description (e.g. a module, shown dimmed)
    filter_text: str = ""  # filterText or label
    sort_text: str = ""  # sortText or label
    insert_text: str = ""  # text to insert, before snippet expansion
    is_snippet: bool = False
    insert_range: Span | None = None  # textEdit range / InsertReplaceEdit.insert / default
    replace_range: Span | None = None  # InsertReplaceEdit.replace / default editRange.replace
    additional_edits: tuple[TextEdit, ...] = ()
    commit_characters: tuple[str, ...] = ()
    preselect: bool = False
    deprecated: bool = False
    index: int = 0  # position in the server's list
    raw: Mapping[str, Any] = field(default_factory=dict, compare=False, hash=False, repr=False)
    source: str = ""  # the plugin that offered it ("" = the language server; core/providers.py)

    @property
    def kind_label(self) -> str:
        return kind_label(self.kind)

    def documentation_text(
        self, *, max_width: int | None = None, max_lines: int | None = None
    ) -> str:
        """Plain-text documentation (after ``completionItem/resolve`` if needed)."""
        return to_plain_text(
            self.raw.get("documentation"), max_width=max_width, max_lines=max_lines
        )


@dataclass(frozen=True, slots=True)
class CompletionList:
    items: tuple[CompletionItem, ...] = ()
    is_incomplete: bool = False


def _ranges(r: Any) -> tuple[Span | None, Span | None]:
    if not r:
        return None, None
    if "insert" in r:  # {insert, replace}
        return span_from_lsp(r.get("insert")), span_from_lsp(r.get("replace"))
    return span_from_lsp(r), None


def completion_item_from_lsp(
    d: Mapping[str, Any], index: int = 0, defaults: Mapping[str, Any] | None = None
) -> CompletionItem:
    defaults = defaults or {}
    label = str(d.get("label", ""))
    fmt = d.get("insertTextFormat", defaults.get("insertTextFormat"))
    te = d.get("textEdit")
    if te:
        text = str(te.get("newText", ""))
        if "range" in te:
            ins, rep = span_from_lsp(te.get("range")), None
        else:
            ins, rep = _ranges(te)
    elif defaults.get("editRange"):
        text = str(d.get("textEditText") or d.get("insertText") or label)
        ins, rep = _ranges(defaults.get("editRange"))
    else:
        text = str(d.get("insertText") or label)
        ins = rep = None
    details = d.get("labelDetails") or {}
    commit = d.get("commitCharacters", defaults.get("commitCharacters")) or ()
    return CompletionItem(
        label=label,
        kind=d.get("kind"),
        detail=str(d.get("detail") or ""),
        label_detail=str(details.get("detail") or ""),
        label_description=str(details.get("description") or ""),
        filter_text=str(d.get("filterText") or label),
        sort_text=str(d.get("sortText") or label),
        insert_text=text,
        is_snippet=fmt == INSERT_TEXT_FORMAT_SNIPPET,
        insert_range=ins,
        replace_range=rep,
        additional_edits=text_edits_from_lsp(d.get("additionalTextEdits")),
        commit_characters=tuple(str(c) for c in commit),
        preselect=bool(d.get("preselect", False)),
        deprecated=COMPLETION_TAG_DEPRECATED in (d.get("tags") or ())
        or bool(d.get("deprecated", False)),
        index=index,
        raw=d,
    )


def completion_list_from_lsp(result: Any) -> CompletionList:
    """``CompletionItem[] | CompletionList | null`` → :class:`CompletionList`."""
    if not result:
        return CompletionList()
    if isinstance(result, Mapping):
        items = result.get("items") or ()
        defaults = result.get("itemDefaults") or {}
        incomplete = bool(result.get("isIncomplete", False))
    else:
        items, defaults, incomplete = result, {}, False
    return CompletionList(
        tuple(completion_item_from_lsp(d, i, defaults) for i, d in enumerate(items)), incomplete
    )


# -- filtering -------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CompletionMatch:
    item: CompletionItem
    score: int
    positions: tuple[int, ...]  # indexes into item.label for highlighting (may be empty)


@dataclass(frozen=True, slots=True)
class FilterResult:
    matches: tuple[CompletionMatch, ...]
    selected: int  # index into ``matches`` to select initially
    rerequest: bool  # list was incomplete: re-query the server on further typing


def _lstrip_punct(word: str) -> str:
    i = 0
    while i < len(word) and not is_word_char(word[i]):
        i += 1
    return word[i:]


COMPLETION_SCORE_LIMIT = 400  # max items fully scored per keystroke


class CompletionFilter:
    """Re-usable filter over one completion list (keep it while the popup is open: fuzzy
    candidates are prepared once and reused on every keystroke).

    Per keystroke: C-level subsequence prefilter on the lower-cased ``filterText``; when more
    than ``score_limit`` items survive, the most promising are scored (``filterText`` starting
    with the word, then containing it, then the rest — each tier in ``sortText`` order).
    """

    def __init__(
        self,
        clist: CompletionList | Sequence[CompletionItem],
        *,
        score_limit: int = COMPLETION_SCORE_LIMIT,
    ) -> None:
        if isinstance(clist, CompletionList):
            self.items, self.is_incomplete = clist.items, clist.is_incomplete
        else:
            self.items, self.is_incomplete = tuple(clist), False
        self.score_limit = score_limit
        self._lows = [fold_case(it.filter_text) for it in self.items]
        self._prep: dict[int, Prepared] = {}

    def __len__(self) -> int:
        return len(self.items)

    def _p(self, i: int) -> Prepared:
        p = self._prep.get(i)
        if p is None:
            p = self._prep[i] = prepare(self.items[i].filter_text)
        return p

    def _words(self, line_text: str, caret: Pos) -> dict[str, list[int]]:
        """Group item indexes by their filter word (usually all share one edit range)."""
        line = line_text.encode("utf-8")
        _, fallback = word_prefix(line_text, caret.col)
        by_start: dict[int, str] = {}
        groups: dict[str, list[int]] = {}
        for i, it in enumerate(self.items):
            r = it.insert_range
            if r is not None and r.start.line == caret.line and r.start.col <= caret.col:
                word = by_start.get(r.start.col)
                if word is None:
                    word = line[r.start.col : caret.col].decode("utf-8", errors="ignore")
                    word = by_start[r.start.col] = word.replace(" ", "")
            else:
                word = fallback
            groups.setdefault(word, []).append(i)
        return groups

    def _cut(self, wl: str, survivors: list[int]) -> list[int]:
        limit = self.score_limit
        if len(survivors) <= limit:
            return survivors
        lows, items = self._lows, self.items
        chosen: dict[int, None] = {}

        def take(cands: list[int]) -> bool:
            room = limit - len(chosen)
            if len(cands) > room:
                cands = heapq.nsmallest(
                    room, cands, key=lambda i: (items[i].sort_text, items[i].index)
                )
            chosen.update(dict.fromkeys(cands))
            return len(chosen) >= limit

        if take([i for i in survivors if lows[i].startswith(wl)]):
            return list(chosen)
        if take([i for i in survivors if i not in chosen and wl in lows[i]]):
            return list(chosen)
        take([i for i in survivors if i not in chosen])
        return list(chosen)

    def filter(self, line_text: str, caret: Pos, *, limit: int = 50) -> FilterResult:
        """Filter and rank for the text typed so far (``caret`` on ``line_text``)."""
        items, lows = self.items, self._lows
        scored: list[tuple[int, str, str, int, int, str]] = []  # (-score, sort, label, idx, i, w)
        for word, idxs in self._words(line_text, caret).items():
            if not word:
                scored += [
                    (0, items[i].sort_text, items[i].label, items[i].index, i, "") for i in idxs
                ]
                continue
            wl = fold_case(word)
            if len(wl) == 1:
                survivors = [i for i in idxs if wl in lows[i]]
            else:
                search = _subseq_regex(wl)
                survivors = [i for i in idxs if search(lows[i])]
            for i in self._cut(wl, survivors):
                m = match_prepared(word, self._p(i), wl)
                if m is not None:
                    it = items[i]
                    scored.append((-m.score, it.sort_text, it.label, it.index, i, word))
        top = heapq.nsmallest(max(limit, 0), scored, key=lambda t: t[:4])
        matches = tuple(self._match(i, word, -neg) for neg, _, _, _, i, word in top)
        selected = next((k for k, m in enumerate(matches) if m.item.preselect), 0)
        return FilterResult(matches, selected, self.is_incomplete)

    def _match(self, i: int, word: str, score: int) -> CompletionMatch:
        it = self.items[i]
        if not word:
            return CompletionMatch(it, 0, ())
        if it.filter_text == it.label:
            m = match_prepared(word, self._p(i), fold_case(word))
        else:  # highlight positions refer to the label
            label = prepare(it.label)
            m = match_prepared(word, label) or match_prepared(_lstrip_punct(word), label)
        return CompletionMatch(it, score, m.positions if m is not None else ())


def filter_completions(
    clist: CompletionList | Sequence[CompletionItem],
    line_text: str,
    caret: Pos,
    *,
    limit: int = 50,
) -> FilterResult:
    """One-shot :meth:`CompletionFilter.filter` (see module docs)."""
    return CompletionFilter(clist).filter(line_text, caret, limit=limit)


def _subseq_regex(q: str) -> Callable[[str], re.Match[str] | None]:
    """Backtracking-free subsequence test (see ``core.goto._subseq_regex``)."""
    return re.compile("".join(f"[^{e}]*+{e}" for e in map(re.escape, q)), re.DOTALL).match


# -- snippets --------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Snippet:
    text: str
    caret: int  # UTF-8 byte offset into ``text``
    selection: tuple[int, int] | None  # first tabstop's placeholder (bytes), None when empty
    tabstops: tuple[tuple[int, int, int], ...] = ()  # (number, start, end) bytes, text order


class _SnippetParser:
    def __init__(self, s: str, variables: Mapping[str, str]) -> None:
        self.s = s
        self.n = len(s)
        self.vars = variables
        self.out: list[str] = []
        self.pos = 0  # length of the output in characters
        self.stops: list[tuple[int, int, int]] = []  # (number, start, end) in characters
        self.placeholders: dict[int, str] = {}  # tabstop -> placeholder text, for mirrors

    def emit(self, text: str) -> None:
        if text:
            self.out.append(text)
            self.pos += len(text)

    def text_since(self, start: int) -> str:
        return "".join(self.out)[start:]

    def stop(self, k: int, start: int) -> None:
        """Record tabstop ``k`` spanning ``start`` → current position (a mirror of an earlier
        placeholder repeats its text)."""
        if self.pos == start and k in self.placeholders:
            self.emit(self.placeholders[k])
        elif self.pos > start:
            self.placeholders.setdefault(k, self.text_since(start))
        self.stops.append((k, start, self.pos))

    def truncate(self, pos: int, n_stops: int) -> None:
        text = "".join(self.out)[:pos]
        self.out = [text]
        self.pos = pos
        del self.stops[n_stops:]

    def parse(self, i: int, nested: bool) -> int:
        s, n = self.s, self.n
        while i < n:
            c = s[i]
            if c == "\\" and i + 1 < n and s[i + 1] in "$}\\":
                self.emit(s[i + 1])
                i += 2
                continue
            if c == "}" and nested:
                return i
            if c == "$":
                j = self.dollar(i)
                if j is not None:
                    i = j
                    continue
            self.emit(c)
            i += 1
        return i

    def _int(self, i: int) -> tuple[int, int] | None:
        j = i
        while j < self.n and self.s[j].isdigit() and self.s[j].isascii():
            j += 1
        return (int(self.s[i:j]), j) if j > i else None

    def _name(self, i: int) -> tuple[str, int] | None:
        s = self.s
        if i < self.n and (s[i] == "_" or (s[i].isascii() and s[i].isalpha())):
            j = i + 1
            while j < self.n and (s[j] == "_" or (s[j].isascii() and s[j].isalnum())):
                j += 1
            return s[i:j], j
        return None

    def _skip_transform(self, i: int) -> int | None:
        """``i`` at the first ``/`` of ``/regex/format/options}`` → index after ``}``."""
        s, n = self.s, self.n
        slashes = 0
        depth = 0  # ${...} nesting inside the format part
        j = i
        while j < n:
            c = s[j]
            if c == "\\":
                j += 2
                continue
            if slashes == 2 and c == "$" and j + 1 < n and s[j + 1] == "{":
                depth += 1
                j += 2
                continue
            if depth and c == "}":
                depth -= 1
            elif not depth and c == "/" and slashes < 3:
                slashes += 1
            elif c == "}" and slashes >= 3:
                return j + 1
            j += 1
        return None

    def dollar(self, i: int) -> int | None:
        s, n = self.s, self.n
        if i + 1 >= n:
            return None
        nxt = s[i + 1]
        num = self._int(i + 1)
        if num is not None:
            self.stop(num[0], self.pos)
            return num[1]
        name = self._name(i + 1)
        if name is not None:
            self.emit(self.vars.get(name[0], ""))
            return name[1]
        if nxt != "{":
            return None
        j = i + 2
        num = self._int(j)
        if num is not None:
            k, j = num
            if j >= n:
                return None
            c = s[j]
            start = self.pos
            if c == "}":
                self.stop(k, start)
                return j + 1
            if c == ":":
                j = self.parse(j + 1, nested=True)
                self.stop(k, start)
                return j + 1 if j < n else j
            if c == "|":
                end = self._choice(j + 1)
                if end is None:
                    return None
                self.stop(k, start)
                return end
            if c == "/":
                end = self._skip_transform(j)
                if end is None:
                    return None
                self.stop(k, start)
                return end
            return None
        name = self._name(j)
        if name is None:
            return None
        var, j = name
        if j >= n:
            return None
        c = s[j]
        value = self.vars.get(var, "")
        if c == "}":
            self.emit(value)
            return j + 1
        if c == ":":
            start, n_stops = self.pos, len(self.stops)
            j = self.parse(j + 1, nested=True)
            if value:
                self.truncate(start, n_stops)
                self.emit(value)
            return j + 1 if j < n else j
        if c == "/":
            end = self._skip_transform(j)
            if end is None:
                return None
            self.emit(value)
            return end
        return None

    def _choice(self, i: int) -> int | None:
        """``i`` after ``|``; emits the first option; returns the index after ``|}``."""
        s, n = self.s, self.n
        options: list[str] = []
        cur: list[str] = []
        j = i
        while j < n:
            c = s[j]
            if c == "\\" and j + 1 < n and s[j + 1] in "$}\\,|":
                cur.append(s[j + 1])
                j += 2
                continue
            if c == ",":
                options.append("".join(cur))
                cur = []
            elif c == "|" and j + 1 < n and s[j + 1] == "}":
                options.append("".join(cur))
                self.emit(options[0])
                return j + 2
            else:
                cur.append(c)
            j += 1
        return None


def expand_snippet(snippet: str, variables: Mapping[str, str] | None = None) -> Snippet:
    """Snippet syntax → plain text, caret and first-placeholder selection (UTF-8 bytes)."""
    p = _SnippetParser(snippet, variables or {})
    p.parse(0, nested=False)
    text = "".join(p.out)

    def b(i: int) -> int:
        return len(text[:i].encode("utf-8"))

    stops = sorted(p.stops, key=lambda t: t[1])  # text order (nested ones are recorded first)
    positive = [t for t in stops if t[0] > 0]
    selection = None
    if positive:
        first = min(positive, key=lambda t: t[0])
        caret = b(first[2])
        if first[2] > first[1]:
            selection = (b(first[1]), caret)
    else:
        final = next((t for t in stops if t[0] == 0), None)
        caret = b(final[1]) if final else len(text.encode("utf-8"))
    return Snippet(text, caret, selection, tuple((k, b(a), b(e)) for k, a, e in stops))


# -- applying --------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CompletionEdit:
    range: Span  # document range to replace (UTF-8 positions)
    text: str  # plain text to insert
    caret: int  # caret after insertion: UTF-8 byte offset into ``text``
    selection: tuple[int, int] | None  # placeholder to select, byte offsets into ``text``
    additional_edits: tuple[TextEdit, ...] = ()  # apply with core.text_edits


def completion_edit(
    item: CompletionItem,
    line_text: str,
    caret: Pos,
    *,
    mode: Literal["insert", "replace"] = "insert",
    variables: Mapping[str, str] | None = None,
    asked_line_len: int | None = None,
) -> CompletionEdit:
    """The edit for accepting ``item`` with the caret at ``caret`` on ``line_text``.

    ``asked_line_len``: the UTF-8 length of the caret's line when the list was asked for.
    The item's range refers to that text; typing (or Backspace) at the caret since then
    moved the range's end by the difference."""
    rng = item.replace_range if mode == "replace" and item.replace_range else item.insert_range
    if rng is None:
        if mode == "replace":
            start, end = word_range(line_text, caret.col)
        else:
            start, end = word_prefix(line_text, caret.col)[0], caret.col
        rng = Span(Pos(caret.line, start), Pos(caret.line, end))
    elif asked_line_len is not None:
        rng = _follow_typing(rng, caret, line_text, asked_line_len)
    elif rng.end.line == caret.line and rng.end < caret and rng.start <= caret:
        rng = Span(rng.start, caret)  # the user kept typing after the request
    if item.is_snippet:
        sn = expand_snippet(item.insert_text, variables)
        text, cpos, sel = sn.text, sn.caret, sn.selection
    else:
        text, cpos, sel = item.insert_text, len(item.insert_text.encode("utf-8")), None
    return CompletionEdit(rng, text, cpos, sel, item.additional_edits)


def _follow_typing(rng: Span, caret: Pos, line_text: str, asked_line_len: int) -> Span:
    """``rng`` (computed for the caret line ``asked_line_len`` bytes long) on the line as
    it is now: what was typed or deleted at the caret moved its end (never before its
    start, never past the line's end)."""
    if rng.end.line != caret.line:
        return rng
    now = len(line_text.encode("utf-8"))
    delta = now - asked_line_len
    if delta == 0:
        return rng
    lo = rng.start.col if rng.start.line == caret.line else 0
    end = min(max(lo, rng.end.col + delta), now)
    return Span(rng.start, Pos(caret.line, end))
