"""The order in which things were focused, most recent first (no wx).

A window uses it for its editor areas (``ui/editor_area.py``): the *active* area is the one
focused last that is still there. The first item is the fallback that never leaves (the main
window's area): removing it is refused, so there is always an active item.

Items are compared by identity, not equality (wx windows compare equal when both are dead).
"""

from __future__ import annotations

from collections.abc import Callable, Iterator


class FocusOrder[T]:
    """Items, most recently focused first; ``base`` is always present."""

    def __init__(self, base: T) -> None:
        self.base = base
        self._items: list[T] = [base]

    def __len__(self) -> int:
        return len(self._items)

    def __iter__(self) -> Iterator[T]:
        return iter(list(self._items))

    def __contains__(self, item: object) -> bool:
        return any(i is item for i in self._items)

    def add(self, item: T) -> None:
        """A new item, not focused yet (last in the order). No-op when present."""
        if item not in self:
            self._items.append(item)

    def touch(self, item: T) -> bool:
        """``item`` got the focus (added when new). True when the head changed."""
        if self._items[0] is item:
            return False
        self._items = [item, *(i for i in self._items if i is not item)]
        return True

    def remove(self, item: T) -> bool:
        """``item`` is gone; the one focused before it becomes the head. The base item is
        never removed. True when the head changed."""
        if item is self.base or item not in self:
            return False
        was_head = self._items[0] is item
        self._items = [i for i in self._items if i is not item]
        return was_head

    def head(self, alive: Callable[[T], bool] | None = None) -> T:
        """The most recently focused item; with ``alive``, the first one that passes (items
        that fail are skipped, not removed). Falls back to the base item."""
        for item in self._items:
            if alive is None or alive(item):
                return item
        return self.base
