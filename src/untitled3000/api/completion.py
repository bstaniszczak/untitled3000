"""Completion providers (Plugin API 1.3.0) — re-exported by ``untitled3000.api``; see
:meth:`untitled3000.api.PluginContext.completion_provider`."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from untitled3000.api import Region, View

__all__ = ["COMPLETION_KINDS", "CompletionItem", "CompletionKind", "CompletionProvider"]

type CompletionKind = Literal[
    "text",
    "method",
    "function",
    "constructor",
    "field",
    "variable",
    "class",
    "interface",
    "module",
    "property",
    "unit",
    "value",
    "enum",
    "keyword",
    "snippet",
    "color",
    "file",
    "reference",
    "folder",
    "enum_member",
    "constant",
    "struct",
    "event",
    "operator",
    "type_parameter",
]
"""The icon of a :class:`CompletionItem` — the language server protocol's kinds, with the
badges the language servers' items get. ``"snippet"`` also means ``insert_text`` is a
snippet (see :class:`CompletionItem`)."""

COMPLETION_KINDS: tuple[str, ...] = (
    "text",
    "method",
    "function",
    "constructor",
    "field",
    "variable",
    "class",
    "interface",
    "module",
    "property",
    "unit",
    "value",
    "enum",
    "keyword",
    "snippet",
    "color",
    "file",
    "reference",
    "folder",
    "enum_member",
    "constant",
    "struct",
    "event",
    "operator",
    "type_parameter",
)
"""Every :data:`CompletionKind`, in the protocol's order."""


@dataclass(frozen=True, slots=True)
class CompletionItem:
    """One entry of the completion list (:meth:`untitled3000.api.PluginContext.
    completion_provider`). Added in API 1.3.0.

    * ``label``: what the list shows (and inserts unless ``insert_text`` is given).
    * ``kind``: the icon (:data:`CompletionKind`). ``"snippet"``: ``insert_text`` is in
      snippet syntax — ``$1``, ``${1:placeholder}``, ``${1|one,two|}``, ``$0`` (the caret
      goes to the first placeholder, its text selected; ``\\$`` is a literal ``$``).
    * ``detail``: a short note shown right of the label (a type, a table's schema);
      ``documentation``: Markdown shown below the list while the item is highlighted
      (as plain text, like a language server's).
    * ``insert_text``: the text inserted (default: ``label``).
    * ``replace``: the text the item replaces, character offsets on the line of the
      position asked about and containing it (default: the identifier characters before
      the caret — letters, digits, ``_``). Give it when your words have other characters
      (``"my table"``, ``schema.table``, ``--flag``). A region that is not on that line
      or does not contain the position is ignored (noted in the Plugins log).
    * ``sort_text``: the order, compared with the other items' (the language server's
      too) when they match what was typed equally well (default: ``label``).
    * ``filter_text``: what the typed text is matched against (default: ``label``).
    """

    label: str
    kind: CompletionKind = "text"
    detail: str | None = None
    documentation: str | None = None
    insert_text: str | None = None
    replace: Region | None = None
    sort_text: str | None = None
    filter_text: str | None = None


type CompletionProvider = Callable[
    [View, int],
    Sequence[CompletionItem] | Awaitable[Sequence[CompletionItem] | None] | None,
]
"""``provider(view, pos) -> [CompletionItem, …] | None``, or an awaitable of it (``pos``:
the caret's character offset)."""
