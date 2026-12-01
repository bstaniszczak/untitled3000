"""Keymaps: key normalisation, layered bindings, chord resolution. Pure logic, no wx.

Key strings are lowercase ``mod+mod+key`` with modifiers in the order
``ctrl, alt, shift, super`` (e.g. ``ctrl+shift+p``, ``ctrl+k``, ``f5``, ``ctrl+/``).
A binding is a sequence of such keys (chords: ``["ctrl+k", "ctrl+d"]``).

Priority: later layers (default → user → project) and later entries within a file win.
While resolving, the highest-priority binding whose ``when`` holds and which either equals the
typed sequence or extends it decides: exact → run the command, longer → wait for the next key.
"""

from __future__ import annotations

import sys
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from untitled3000.core import jsonc
from untitled3000.core import when as when_mod

MODIFIERS = ("ctrl", "alt", "shift", "super")
_MOD_ALIASES = {"control": "ctrl", "cmd": "super", "win": "super", "meta": "super", "option": "alt"}
_KEY_ALIASES = {
    "esc": "escape",
    "return": "enter",
    "del": "delete",
    "ins": "insert",
    "pgup": "pageup",
    "page_up": "pageup",
    "pgdn": "pagedown",
    "pagedown": "pagedown",
    "page_down": "pagedown",
    "spacebar": "space",
    "bs": "backspace",
    "plus": "+",
    "minus": "-",
    "comma": ",",
    "period": ".",
    "slash": "/",
    "backslash": "\\",
}
LAYERS = ("default", "plugins", "user", "project")  # "plugins": manifest key bindings


class KeymapError(ValueError):
    pass


def _split(s: str) -> list[str]:
    """Split ``ctrl+shift+p`` / ``ctrl++`` / ``+`` into parts (last part is the key)."""
    if s == "+":
        return ["+"]
    if s.endswith("++"):
        return [*s[:-2].split("+"), "+"]
    return s.split("+")


def normalize_key(key: str) -> str:
    s = key.strip().lower()
    if not s:
        raise KeymapError("empty key")
    *mods, main = _split(s)
    main = _KEY_ALIASES.get(main, main)
    if not main:
        raise KeymapError(f"bad key: {jsonc.quote(key)}")
    norm_mods = set()
    for m in mods:
        m = _MOD_ALIASES.get(m, m)
        if m not in MODIFIERS:
            raise KeymapError(f"unknown modifier {jsonc.quote(m)} in {jsonc.quote(key)}")
        norm_mods.add(m)
    return "+".join([*(m for m in MODIFIERS if m in norm_mods), main])


IS_MAC = sys.platform == "darwin"

# macOS labels (Apple's style): wx maps our ``ctrl`` to Command and ``alt`` to Option there,
# and the physical Control key arrives as ``super`` (ui/keys.py). Symbols in Apple's order
# ⌃ ⌥ ⇧ ⌘, no separators: ``ctrl+shift+p`` → ``⇧⌘P``.
_MAC_MODS = {"super": "⌃", "alt": "⌥", "shift": "⇧", "ctrl": "⌘"}
_MAC_KEYS = {
    "enter": "↩",
    "escape": "⎋",
    "backspace": "⌫",
    "delete": "⌦",
    "tab": "⇥",
    "up": "↑",
    "down": "↓",
    "left": "←",
    "right": "→",
    "pageup": "⇞",
    "pagedown": "⇟",
    "home": "↖",
    "end": "↘",
    "space": "Space",
}


def _main_label(p: str) -> str:
    if len(p) == 1 or (p.startswith("f") and p[1:].isdigit()):
        return p.upper()
    return {"pageup": "PageUp", "pagedown": "PageDown"}.get(p, p.capitalize())


def format_key(key: str, *, mac: bool | None = None) -> str:
    """``ctrl+shift+p`` → ``Ctrl+Shift+P`` (for menus and the palette); on macOS (or with
    ``mac=True``) Apple's style ``⇧⌘P``."""
    if IS_MAC if mac is None else mac:
        parts = [p for p in _split(key) if p]
        mods = {p for p in parts[:-1] if p in MODIFIERS}
        main = parts[-1] if parts else ""
        if main in MODIFIERS and len(parts) == 1:
            return _MAC_MODS[main]
        label = "".join(_MAC_MODS[m] for m in ("super", "alt", "shift", "ctrl") if m in mods)
        return label + _MAC_KEYS.get(main, _main_label(main))
    out = []
    for p in _split(key):
        if not p:
            continue
        if p in MODIFIERS:
            out.append(p.capitalize())
        else:
            out.append(_main_label(p))
    return "+".join(out)


def format_keys(keys: Iterable[str], *, mac: bool | None = None) -> str:
    """A key sequence: ``Ctrl+K, Ctrl+O``; on macOS ``⌘K ⌘O``."""
    mac = IS_MAC if mac is None else mac
    return (" " if mac else ", ").join(format_key(k, mac=mac) for k in keys)


def key_label(*keys: str, mac: bool | None = None) -> str:
    """A shortcut written in the keymap format, labelled for this platform — for hints and
    tooltips that name a key: ``key_label("alt+r")`` → ``Alt+R``, on macOS ``⌥R``; several
    keys are a chord (``key_label("ctrl+k", "ctrl+o")`` → ``Ctrl+K, Ctrl+O`` / ``⌘K ⌘O``)."""
    return format_keys([normalize_key(k) for k in keys], mac=mac)


def shortcut(
    keymap: Keymap | None,
    command: str,
    args: Mapping[str, Any] | None = None,
    *,
    fallback: Iterable[str] = (),
    mac: bool | None = None,
) -> str:
    """The label of the key bound to ``command`` (the user's key map included), else of
    ``fallback`` (keymap-format keys), else ``""``."""
    keys = keymap.keys_for(command, args) if keymap is not None else None
    if not keys:
        keys = tuple(normalize_key(k) for k in fallback)
    return format_keys(keys, mac=mac) if keys else ""


@dataclass(frozen=True)
class Binding:
    keys: tuple[str, ...]
    command: str
    args: Mapping[str, Any] = field(default_factory=dict)
    when: str | None = None
    source: str = "default"

    def matches_command(self, command: str, args: Mapping[str, Any] | None) -> bool:
        return self.command == command and dict(self.args) == dict(args or {})


def parse_bindings(obj: Any, *, source: str) -> list[Binding]:
    if obj is None:
        return []
    if not isinstance(obj, list):
        raise KeymapError(f"{source}: keymap must be a list")
    out: list[Binding] = []
    for i, item in enumerate(obj):
        where = f"{source}[{i}]"
        if not isinstance(item, dict):
            raise KeymapError(f"{where}: entry must be an object")
        keys = item.get("keys")
        command = item.get("command")
        if not isinstance(keys, list) or not keys or not all(isinstance(k, str) for k in keys):
            raise KeymapError(f"{where}: 'keys' must be a non-empty list of strings")
        if not isinstance(command, str) or not command:
            raise KeymapError(f"{where}: 'command' must be a string")
        args = item.get("args", {})
        if not isinstance(args, dict):
            raise KeymapError(f"{where}: 'args' must be an object")
        when = item.get("when")
        if when is not None:
            if not isinstance(when, str):
                raise KeymapError(f"{where}: 'when' must be a string")
            try:
                when_mod.compile_when(when)
            except when_mod.WhenError as e:
                raise KeymapError(f"{where}: {e}") from None
        try:
            norm = tuple(normalize_key(k) for k in keys)
        except KeymapError as e:
            raise KeymapError(f"{where}: {e}") from None
        out.append(Binding(norm, command, args, when, source))
    return out


def load_bindings(path: Path, *, source: str) -> list[Binding]:
    """Load a keymap file; ``source`` is the layer name stored on each binding."""
    try:
        obj = jsonc.load(path)
    except FileNotFoundError:
        return []
    except jsonc.JsoncError as e:
        raise KeymapError(str(e)) from None
    except UnicodeDecodeError as e:  # a ValueError: not UTF-8
        raise KeymapError(f"{path}: not UTF-8 text ({e.reason} at byte {e.start})") from None
    except OSError as e:  # locked, a folder, no permission
        raise KeymapError(f"{path}: cannot read ({e.strerror or e})") from None
    bindings = parse_bindings(obj, source=str(path))
    return [Binding(b.keys, b.command, b.args, b.when, source) for b in bindings]


class Keymap:
    def __init__(self) -> None:
        self._layers: dict[str, list[Binding]] = {name: [] for name in LAYERS}
        self._by_first: dict[str, list[Binding]] = {}  # highest priority first

    def set_layer(self, name: str, bindings: list[Binding]) -> None:
        if name not in self._layers:
            raise KeyError(name)
        self._layers[name] = list(bindings)
        self._reindex()

    def _reindex(self) -> None:
        idx: dict[str, list[Binding]] = {}
        for b in reversed(self.bindings()):
            idx.setdefault(b.keys[0], []).append(b)
        self._by_first = idx

    def bindings(self) -> list[Binding]:
        """All bindings, lowest priority first."""
        return [b for name in LAYERS for b in self._layers[name]]

    def candidates(self, first_key: str) -> list[Binding]:
        return self._by_first.get(first_key, [])

    def keys_for(
        self, command: str, args: Mapping[str, Any] | None = None
    ) -> tuple[str, ...] | None:
        """Highest-priority key sequence bound to ``command`` with exactly ``args``."""
        for b in reversed(self.bindings()):
            if b.matches_command(command, args):
                return b.keys
        return None


@dataclass(frozen=True)
class Resolution:
    kind: Literal["command", "pending", "cancelled", "none"]
    binding: Binding | None = None
    sequence: tuple[str, ...] = ()


class KeyResolver:
    """Stateful chord resolver: feed it normalised keys, it tells what to do."""

    def __init__(self, keymap: Keymap) -> None:
        self.keymap = keymap
        self.pending: tuple[str, ...] = ()

    def reset(self) -> None:
        self.pending = ()

    def feed(self, key: str, ctx: Mapping[str, Any]) -> Resolution:
        seq = (*self.pending, key)
        if self.pending and key == "escape":
            self.pending = ()
            return Resolution("cancelled", sequence=seq)
        n = len(seq)
        for b in self.keymap.candidates(seq[0]):
            if len(b.keys) < n or b.keys[:n] != seq:
                continue
            if not when_mod.evaluate(b.when, ctx):
                continue
            if len(b.keys) == n:
                self.pending = ()
                return Resolution("command", b, seq)
            self.pending = seq
            return Resolution("pending", sequence=seq)
        was_pending = bool(self.pending)
        self.pending = ()
        return Resolution("cancelled" if was_pending else "none", sequence=seq)
