"""The views of a terminal's tab (pure; the Terminal pane's bottom tabs — ``docs/dev/terminal.md``).

A terminal's tab shows its **console** or one of the views offered for it (the Agent changes
list of a Claude Code terminal). While a terminal has such views the pane has tabs at its
bottom: *Console* first, then one per view. The console keeps running while it is covered;
a view can say that the covered console wants the user — *Console* then carries a dot.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence

#: the key of a terminal's own view
CONSOLE = "console"
CONSOLE_TITLE = "Console"
#: added to *Console* while the covered console wants the user
ATTENTION = "●"


def shown_key(wanted: str | None, available: Iterable[str]) -> str:
    """What a tab shows: ``wanted`` when the terminal has that view, else its console."""
    return wanted if wanted is not None and wanted in set(available) else CONSOLE


def tab_labels(
    views: Sequence[tuple[str, str]], shown: str, attention: bool = False
) -> list[tuple[str, str]]:
    """The bottom tabs ``(key, label)`` of a terminal with ``views`` (``(key, title)``) whose
    tab shows ``shown``: none without views; else *Console* — with the dot when ``attention``
    and a view covers the console — and the views."""
    if not views:
        return []
    marked = attention and shown != CONSOLE
    console = f"{CONSOLE_TITLE} {ATTENTION}" if marked else CONSOLE_TITLE
    return [(CONSOLE, console), *views]
