"""Deferred calls on the GUI thread, through the :class:`Dispatcher` (never raw ``wx.CallAfter``).

Most deferrals target a window or a widget that may be gone by the time the call runs (a tab
closed, a popup dismissed). :func:`post_alive` / :func:`later_alive` drop the call then, so the
caller needs no liveness check of its own. ``guard`` is the object whose truthiness says whether
it is still alive (a ``wx.Window``: ``False`` once destroyed); pass ``None`` for no check.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable

    from untitled3000.core.async_bridge import Cancellable, Dispatcher


def _guarded(
    guard: object, fn: Callable[..., Any], args: tuple[Any, ...], kwargs: dict[str, Any]
) -> Callable[[], None]:
    def run() -> None:
        if guard is None or guard:
            fn(*args, **kwargs)

    return run


def post_alive(
    dispatcher: Dispatcher, guard: object, fn: Callable[..., Any], *args: Any, **kwargs: Any
) -> None:
    """Run ``fn(*args, **kwargs)`` on the next dispatcher turn, unless ``guard`` is dead by then."""
    dispatcher.post(_guarded(guard, fn, args, kwargs))


def later_alive(
    dispatcher: Dispatcher,
    delay: float,
    guard: object,
    fn: Callable[..., Any],
    *args: Any,
    **kwargs: Any,
) -> Cancellable:
    """Run ``fn(*args, **kwargs)`` after ``delay`` seconds, unless ``guard`` is dead by then."""
    return dispatcher.call_later(delay, _guarded(guard, fn, args, kwargs))
