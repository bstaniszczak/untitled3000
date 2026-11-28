"""Watch expressions of a project (pure model; the UI owns it on the GUI thread).

The debugger evaluates every watch with ``evaluate(expression, frame_id, context="watch")``
whenever the debuggee stops; the results are session state and live in the UI, not here.
Persisted as a list of expressions (:meth:`WatchList.to_json` / :meth:`WatchList.from_json`).
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class Watch:
    id: int
    expression: str


class WatchList:
    def __init__(self) -> None:
        self._items: list[Watch] = []
        self._ids = itertools.count(1)

    def __len__(self) -> int:
        return len(self._items)

    def items(self) -> list[Watch]:
        return list(self._items)

    def get(self, watch_id: int) -> Watch | None:
        return next((w for w in self._items if w.id == watch_id), None)

    def add(self, expression: str) -> Watch | None:
        """Append a watch; blank expressions are ignored (None)."""
        expr = expression.strip()
        if not expr:
            return None
        w = Watch(next(self._ids), expr)
        self._items.append(w)
        return w

    def edit(self, watch_id: int, expression: str) -> Watch | None:
        """Change the expression; a blank one removes the watch (None)."""
        expr = expression.strip()
        for i, w in enumerate(self._items):
            if w.id == watch_id:
                if not expr:
                    del self._items[i]
                    return None
                self._items[i] = Watch(watch_id, expr)
                return self._items[i]
        return None

    def remove(self, watch_id: int) -> bool:
        n = len(self._items)
        self._items = [w for w in self._items if w.id != watch_id]
        return len(self._items) != n

    def move(self, watch_id: int, index: int) -> None:
        w = self.get(watch_id)
        if w is None:
            return
        self._items.remove(w)
        self._items.insert(max(0, min(index, len(self._items))), w)

    def clear(self) -> None:
        self._items = []

    def to_json(self) -> list[str]:
        return [w.expression for w in self._items]

    @classmethod
    def from_json(cls, data: Any) -> WatchList:
        wl = cls()
        if isinstance(data, list):
            for x in data:
                if isinstance(x, str):
                    wl.add(x)
        return wl
