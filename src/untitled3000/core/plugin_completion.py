"""Completion providers of plugins (Plugin API 1.3.0): the pure rules.

A plugin registers a provider with ``ctx.completion_provider(fn, syntaxes=…, globs=…,
trigger_characters=…)`` (which files: ``core/providers.py`` selectors); the editor asks the
providers that apply next to its language servers and shows their items in one list
(``ui/plugins/providers.py`` runs them, ``ui/lsp/completion.py`` owns the popup).

* :func:`check_trigger_characters` — a provider's trigger characters, validated.
* :func:`replace_columns` — a plugin item's ``replace`` region (character offsets) → UTF-8
  columns on the caret's line; None when it is not on that line or does not contain the
  position asked about (the editor then replaces the word before the caret).
* :func:`plugin_completion` — a checked plugin item → :class:`~untitled3000.core.completion.
  CompletionItem` (``source`` = the plugin): kind name → protocol kind, ``documentation``
  as Markdown, kind ``snippet`` = snippet syntax, ``replace`` as an insert range (start →
  the caret when asked) plus a replace range (the whole region).
* :func:`merge_completions` — one list: the language server's items first (their order
  and indexes unchanged), then each provider's in plugin-name order; a plugin item with
  the label and inserted text of an earlier item is left out. The popup ranks the union
  by match score, then ``sort_text`` (``CompletionFilter``) — so the sources interleave
  like one server's items.
* :func:`plugin_completion_edit` — accepting a plugin item: its whole ``replace`` region
  is replaced, the part after the caret following the caret when the user typed on.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from typing import Any

from untitled3000.core.completion import (
    CompletionEdit,
    CompletionItem,
    CompletionItemKind,
    CompletionList,
    completion_edit,
)
from untitled3000.core.textpos import Pos, Span

COMPLETION_TIMEOUT_S = 1.0
MAX_COMPLETION_ITEMS = 5000  # per answer of a provider; the rest is dropped


def check_trigger_characters(value: Any) -> tuple[str, ...]:
    """A provider's trigger characters: a list (or tuple) of single characters, duplicates
    dropped. ``TypeError`` for a bare string or a non-string item, ``ValueError`` for a
    string that is not one character."""
    if isinstance(value, str) or not isinstance(value, Sequence):
        raise TypeError('trigger_characters must be a list of characters, e.g. ["."]')
    out: dict[str, None] = {}
    for c in value:
        if not isinstance(c, str):
            raise TypeError(f"trigger_characters contains a {type(c).__name__}, not a str")
        if len(c) != 1:
            raise ValueError(f"trigger character {c!r} is not a single character")
        out[c] = None
    return tuple(out)


def _byte_col(line_text: str, chars: int) -> int:
    return len(line_text[:chars].encode("utf-8"))


def replace_columns(
    begin: int, end: int, *, pos: int, line_start: int, line_text: str
) -> tuple[int, int, int] | None:
    """``(start, caret, end)`` UTF-8 columns of a ``replace`` region ``begin..end``
    (character offsets) on the line of character offset ``pos`` — the line starts at
    character ``line_start`` and holds ``line_text`` (without its line break). None when
    the region is not on that line or does not contain ``pos``."""
    if begin > end:
        begin, end = end, begin
    n = len(line_text)
    if not line_start <= begin <= pos <= end <= line_start + n:
        return None
    return (
        _byte_col(line_text, begin - line_start),
        _byte_col(line_text, pos - line_start),
        _byte_col(line_text, end - line_start),
    )


def plugin_completion(
    *,
    label: str,
    kind: str = "text",
    detail: str | None = None,
    documentation: str | None = None,
    insert_text: str | None = None,
    sort_text: str | None = None,
    filter_text: str | None = None,
    line: int = 0,
    columns: tuple[int, int, int] | None = None,
    source: str,
) -> CompletionItem:
    """A plugin's (checked) item for the popup — see the module doc. ``columns``: from
    :func:`replace_columns` on ``line`` (None: the word before the caret)."""
    try:
        number = int(CompletionItemKind[kind.upper()])
    except KeyError:
        number = int(CompletionItemKind.TEXT)
    ins = rep = None
    if columns is not None:
        start, caret, end = columns
        ins = Span(Pos(line, start), Pos(line, caret))
        rep = Span(Pos(line, start), Pos(line, end))
    raw: dict[str, Any] = {}
    if documentation:
        raw["documentation"] = {"kind": "markdown", "value": documentation}
    return CompletionItem(
        label=label,
        kind=number,
        detail=detail or "",
        filter_text=filter_text or label,
        sort_text=sort_text or label,
        insert_text=label if insert_text is None else insert_text,
        is_snippet=kind == "snippet",
        insert_range=ins,
        replace_range=rep,
        raw=raw,
        source=source,
    )


def merge_completions(
    lsp: CompletionList, plugins: Sequence[Sequence[CompletionItem]]
) -> CompletionList:
    """The language server's list and the plugins' items (each provider's, already in
    plugin-name order) as one list (module doc); ``is_incomplete`` is the server's."""
    if not any(plugins):
        return lsp
    items = list(lsp.items)
    seen = {(it.label, it.insert_text) for it in items}
    for part in plugins:
        for it in part:
            key = (it.label, it.insert_text)
            if key in seen:
                continue
            seen.add(key)
            items.append(replace(it, index=len(items)))
    return CompletionList(tuple(items), lsp.is_incomplete)


def plugin_completion_edit(item: CompletionItem, line_text: str, caret: Pos) -> CompletionEdit:
    """The edit for accepting a plugin's ``item`` with the caret at ``caret`` (module
    doc): :func:`~untitled3000.core.completion.completion_edit`, its range reaching to the
    end of the item's ``replace`` region — as far past the caret as the region reached
    past the caret when the list was asked for."""
    edit = completion_edit(item, line_text, caret)
    ins, rep = item.insert_range, item.replace_range
    if (
        ins is None
        or rep is None
        or not (ins.end.line == rep.end.line == caret.line)
        or rep.end.col <= ins.end.col
    ):
        return edit
    tail = rep.end.col - ins.end.col
    end = min(caret.col + tail, len(line_text.encode("utf-8")))
    start = edit.range.start
    end = max(end, caret.col, start.col if start.line == caret.line else 0)
    return replace(edit, range=Span(start, Pos(caret.line, end)))
