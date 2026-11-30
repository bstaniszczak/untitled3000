"""Plugins' state per tab (Plugin API 1.2.0: ``View.get_state`` / ``View.set_state``). No wx.

Each tab (its :class:`~untitled3000.core.buffer.Buffer`) keeps ``plugin_state``: plugin name
→ a JSON object that only that plugin reads and writes (e.g. the connection of a SQL console).
The session saves it with the tab (``ViewState.plugin_state``, ``"plugin_state"`` in
``session.json``) — untitled tabs too — so it comes back after a restart / hot exit.

Rules (``tests/vectors/view_state``):

* A state is a JSON **object** (a dict with string keys) of at most :data:`MAX_STATE_BYTES`
  as compact UTF-8 JSON; it is stored as a normalised copy (tuples become lists), so what a
  plugin changes afterwards in its own dict is not stored.
* Setting ``{}`` removes the plugin's entry; a tab without entries saves no field at all.
* Reading a session is tolerant: entries whose key is not a plugin name or whose value is
  not a valid state are dropped, never an error.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from typing import Any

MAX_STATE_BYTES = 512 * 1024
"""The largest state of one plugin in one tab (compact JSON, UTF-8) — as a web pane's."""

_PLUGIN_NAME = re.compile(r"^[a-z][a-z0-9_]{0,63}$")  # core/plugin_manifest.NAME_RE

type PluginStates = dict[str, dict[str, Any]]


def check_state(obj: object, *, max_bytes: int = MAX_STATE_BYTES) -> dict[str, Any]:
    """``obj`` as a stored state: a normalised copy. ``TypeError`` when it is not a JSON
    object (a dict with str keys whose values are JSON data — no NaN / Infinity),
    ``ValueError`` when it is larger than ``max_bytes``."""
    if not isinstance(obj, dict):
        raise TypeError(f"a view state must be a dict (a JSON object), not {type(obj).__name__}")
    if not _str_keys(obj):  # json.dumps would turn them into strings silently
        raise TypeError("the view state is not JSON data: an object key is not a string")
    try:
        text = json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as e:
        raise TypeError(f"the view state is not JSON data: {e}") from None
    if len(text) > max_bytes or len(text.encode("utf-8", "surrogatepass")) > max_bytes:
        raise ValueError(f"the view state is larger than {max_bytes} bytes")
    return json.loads(text)


def _str_keys(value: object, depth: int = 0) -> bool:
    if depth > 200:  # json.dumps reports deeper nesting itself
        return True
    if isinstance(value, dict):
        return all(isinstance(k, str) and _str_keys(v, depth + 1) for k, v in value.items())
    if isinstance(value, list | tuple):
        return all(_str_keys(v, depth + 1) for v in value)
    return True


def is_plugin_name(name: object) -> bool:
    return isinstance(name, str) and _PLUGIN_NAME.match(name) is not None


def set_state(states: PluginStates, plugin: str, obj: object) -> PluginStates:
    """``states`` with ``plugin``'s entry replaced by ``obj`` (checked, see
    :func:`check_state`); ``{}`` removes it. A new mapping; ``states`` is not changed."""
    if not is_plugin_name(plugin):
        raise ValueError(f"not a plugin name: {plugin!r}")
    state = check_state(obj)
    out = dict(states)
    if state:
        out[plugin] = state
    else:
        out.pop(plugin, None)
    return out


def get_state(states: Mapping[str, Mapping[str, Any]], plugin: str) -> dict[str, Any]:
    """A copy of ``plugin``'s state (``{}`` when it has none)."""
    state = states.get(plugin)
    return json.loads(json.dumps(state)) if state else {}


def parse_states(raw: object) -> PluginStates:
    """The ``plugin_state`` of a tab read from a session (tolerant: bad entries dropped)."""
    if not isinstance(raw, dict):
        return {}
    out: PluginStates = {}
    for plugin, value in raw.items():
        if not is_plugin_name(plugin):
            continue
        try:
            state = check_state(value)
        except TypeError, ValueError:
            continue
        if state:
            out[plugin] = state
    return out


def keep_plugins(states: PluginStates, known: Callable[[str], bool]) -> PluginStates:
    """``states`` without the entries of plugins ``known`` rejects (uninstalled ones)."""
    return {p: s for p, s in states.items() if known(p)}
