"""Colour themes: UI colours + scope styles (pure data; the ui applies them)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from untitled3000.core import jsonc

_HEX = re.compile(r"^#(?:[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")

DEFAULT_THEME = "untitled-dark"
#: short names accepted for the ``theme`` setting
THEME_ALIASES: dict[str, str] = {"dark": "untitled-dark", "light": "untitled-light"}


def resolve_theme_name(name: str) -> str:
    """``"light"`` / ``"dark"`` → the built-in theme's file name; other names unchanged."""
    key = name.strip()
    return THEME_ALIASES.get(key.lower(), key)


class ThemeError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class ScopeStyle:
    fg: str | None = None
    bg: str | None = None
    bold: bool = False
    italic: bool = False
    underline: bool = False


@dataclass(frozen=True)
class Theme:
    name: str
    dark: bool
    ui: dict[str, str] = field(default_factory=dict)
    scopes: dict[str, ScopeStyle] = field(default_factory=dict)

    def color(self, key: str, fallback: str | None = None) -> str:
        v = self.ui.get(key, fallback)
        if v is None:
            raise KeyError(f"theme {self.name!r} has no ui colour {key!r}")
        return v

    def scope(self, name: str) -> ScopeStyle:
        """Style for a scope; dotted names fall back to the parent (``string.doc`` → ``string``)."""
        while True:
            s = self.scopes.get(name)
            if s is not None:
                return s
            if "." not in name:
                return self.scopes.get("default", ScopeStyle(fg=self.ui.get("foreground")))
            name = name.rsplit(".", 1)[0]


def _check_color(v: Any, where: str) -> str:
    if not isinstance(v, str) or not _HEX.match(v):
        raise ThemeError(f"{where}: expected #rrggbb colour, got {v!r}")
    return v.lower()


def parse_theme(obj: Any, *, source: str = "<theme>") -> Theme:
    if not isinstance(obj, dict):
        raise ThemeError(f"{source}: theme must be an object")
    ui_obj = obj.get("ui", {})
    scopes_obj = obj.get("scopes", {})
    if not isinstance(ui_obj, dict) or not isinstance(scopes_obj, dict):
        raise ThemeError(f"{source}: 'ui' and 'scopes' must be objects")
    ui = {k: _check_color(v, f"{source}: ui.{k}") for k, v in ui_obj.items()}
    scopes: dict[str, ScopeStyle] = {}
    for name, spec in scopes_obj.items():
        if not isinstance(spec, dict):
            raise ThemeError(f"{source}: scope {name!r} must be an object")
        scopes[name] = ScopeStyle(
            fg=_check_color(spec["fg"], f"{source}: {name}.fg") if "fg" in spec else None,
            bg=_check_color(spec["bg"], f"{source}: {name}.bg") if "bg" in spec else None,
            bold=bool(spec.get("bold", False)),
            italic=bool(spec.get("italic", False)),
            underline=bool(spec.get("underline", False)),
        )
    return Theme(str(obj.get("name", "Unnamed")), bool(obj.get("dark", True)), ui, scopes)


def load_theme(path: Path) -> Theme:
    return parse_theme(jsonc.load(path), source=str(path))


def find_theme(name: str, dirs: list[Path]) -> Path | None:
    for d in dirs:
        p = d / f"{name}.jsonc"
        if p.is_file():
            return p
    return None
