"""Disposable handles: everything registered (commands, handlers, ...) can be undone."""

from __future__ import annotations

from collections.abc import Callable


class Disposable:
    __slots__ = ("_fn",)

    def __init__(self, fn: Callable[[], None] | None = None) -> None:
        self._fn = fn

    def dispose(self) -> None:
        fn, self._fn = self._fn, None
        if fn is not None:
            fn()

    @property
    def disposed(self) -> bool:
        return self._fn is None


class DisposableGroup(Disposable):
    """Collects disposables and disposes them in reverse order (e.g. a plugin's subscriptions)."""

    __slots__ = ("_items",)

    def __init__(self) -> None:
        super().__init__(self._dispose_all)
        self._items: list[Disposable] = []

    def add(self, d: Disposable) -> Disposable:
        self._items.append(d)
        return d

    def _dispose_all(self) -> None:
        items, self._items = self._items, []
        for d in reversed(items):
            d.dispose()
