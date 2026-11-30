"""Hover and go-to-definition providers (Plugin API 1.2.0) — re-exported by
``untitled3000.api``; see :meth:`untitled3000.api.PluginContext.hover_provider` and
:meth:`untitled3000.api.PluginContext.definition_provider`."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from untitled3000.api import Region, View

__all__ = ["DefinitionProvider", "Hover", "HoverProvider", "Location"]


@dataclass(frozen=True, slots=True)
class Hover:
    """What a hover provider returns: ``markdown`` is shown in the hover tip (converted to
    plain text like a language server's hover: code blocks kept, emphasis / links / HTML
    entities reduced to their text — never rendered as HTML). ``region``: the text the
    hover is about (e.g. the whole issue key), character offsets; the tip is placed at
    its start when no language server answered too. Added in API 1.2.0."""

    markdown: str
    region: Region | None = None


@dataclass(frozen=True, slots=True)
class Location:
    """A go-to-definition target: ``line`` and ``column`` are 0-based, ``column`` in
    characters (like :meth:`untitled3000.api.Window.open_file`). ``title`` is shown in the
    list when there are several targets (default: the path and line). Added in API
    1.2.0."""

    path: Path
    line: int
    column: int = 0
    title: str | None = None


type HoverProvider = Callable[[View, int], Hover | Awaitable[Hover | None] | None]
"""``provider(view, pos) -> Hover | None``, or an awaitable of it (``pos``: the character
offset hovered or at the caret)."""

type DefinitionProvider = Callable[
    [View, int], Sequence[Location] | Awaitable[Sequence[Location] | None] | None
]
"""``provider(view, pos) -> [Location, …] | None``, or an awaitable of it."""
