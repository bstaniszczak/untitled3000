"""Context keys set by plugins (Plugin API 1.1.0, ``ctx.set_context``) — pure.

A plugin sets keys for ``when`` clauses (its key bindings, menus, commands) in **its own
namespace**: ``<plugin name>.<name>`` — ``vim.mode``, ``vim.ctrl.r``. A value is a bool, a
number or a string (what ``when`` compares); ``None`` removes the key.

A key is set either **globally** or **for one view** (a tab, by its buffer id). The keys a
``when`` clause sees are the global ones overlaid by those of *the* view — the focused
editor, or the window's active tab when the focus is elsewhere (the caller decides which).
So a plugin with a mode per tab (Vim) sets ``vim.mode`` per view and never runs code on
a key press.

:class:`ContextStore` keeps the values of every plugin; :func:`check_key` /
:func:`check_value` validate them (error codes: ``bad_key``, ``outside_namespace``,
``bad_value``).
"""

from __future__ import annotations

import math
import re
from typing import Any

type ContextValue = bool | int | float | str

#: identifiers ``when`` accepts, with at least one dot: ``plugin.name``, ``plugin.a.b``
_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z0-9_]+)+")


class ContextKeyError(ValueError):
    """A key or value a plugin may not set; ``code`` is the stable error code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def check_key(plugin: str, key: object) -> str | None:
    """None when ``plugin`` may set ``key``, else an error code: ``bad_key`` (not a string,
    or not an identifier ``when`` can read) or ``outside_namespace`` (not ``<plugin>.…``)."""
    if not isinstance(key, str) or _KEY.fullmatch(key) is None:
        return "bad_key"
    if not key.startswith(plugin + "."):
        return "outside_namespace"
    return None


def check_value(value: object) -> str | None:
    """None for a value ``when`` can compare (bool, int, finite float, str) or ``None``
    (= remove), else ``bad_value``."""
    if value is None or isinstance(value, bool | int | str):
        return None
    if isinstance(value, float) and math.isfinite(value):
        return None
    return "bad_value"


def validate(plugin: str, key: object, value: object) -> None:
    """Raise :class:`ContextKeyError` for a key / value :func:`check_key` /
    :func:`check_value` reject."""
    code = check_key(plugin, key)
    if code == "bad_key":
        raise ContextKeyError(code, f"context key {key!r}: use letters, digits, _ and dots")
    if code == "outside_namespace":
        raise ContextKeyError(code, f"context key {key!r} must start with {plugin + '.'!r}")
    if check_value(value) is not None:
        raise ContextKeyError(
            "bad_value",
            f"context key {key!r}: the value must be a bool, a number, a string or None,"
            f" not {type(value).__name__}",
        )


class ContextStore:
    """Plugin-defined context keys: global values and values per view (buffer id)."""

    def __init__(self) -> None:
        self._global: dict[str, ContextValue] = {}
        self._views: dict[int, dict[str, ContextValue]] = {}

    def __bool__(self) -> bool:
        return bool(self._global or self._views)

    def set(self, plugin: str, key: str, value: Any, view: int | None = None) -> None:
        """Set (``None``: remove) ``key`` globally or for ``view``; raises
        :class:`ContextKeyError` for a key outside ``plugin``'s namespace or a bad value."""
        validate(plugin, key, value)
        target = self._global if view is None else self._views.setdefault(view, {})
        if value is None:
            target.pop(key, None)
            if view is not None and not target:
                del self._views[view]
        else:
            target[key] = value

    def drop_plugin(self, plugin: str) -> None:
        """Remove every key of ``plugin`` (it stopped)."""
        prefix = plugin + "."
        for k in [k for k in self._global if k.startswith(prefix)]:
            del self._global[k]
        for view, keys in list(self._views.items()):
            for k in [k for k in keys if k.startswith(prefix)]:
                del keys[k]
            if not keys:
                del self._views[view]

    def drop_view(self, view: int) -> None:
        """Forget the values of a closed view."""
        self._views.pop(view, None)

    def keys(self, view: int | None) -> dict[str, ContextValue]:
        """What ``when`` sees with ``view`` focused (None: no view): the global keys,
        overridden by ``view``'s."""
        out = dict(self._global)
        if view is not None:
            out.update(self._views.get(view, {}))
        return out
