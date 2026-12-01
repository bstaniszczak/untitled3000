"""Hover and definition providers of plugins (Plugin API 1.2.0): the pure rules.

A plugin registers a provider with ``ctx.hover_provider(fn, syntaxes=…, globs=…)`` or
``ctx.definition_provider(…)``; the editor asks the providers that apply to a file next to
its language servers and merges the answers (``ui/plugins/providers.py`` runs them,
``ui/lsp/features.py`` shows the result).

* :class:`Selector` / :func:`make_selector` / :func:`selector_matches` — which files a
  provider is for: ``syntaxes`` (syntax ids) and ``globs`` (file patterns, ``core/globs.py``
  syntax); ``None`` = no restriction, both given = both must hold. A glob without ``/``
  is matched against the file name (``*.html``, ``urls.py``); one with ``/`` against the
  path relative to the project root (``templates/**/*.html``) and against the whole path
  (``**/templates/*.html`` matches anywhere). An untitled tab has no path: no glob matches
  it.
* :func:`merge_hovers` — the hover text: the language server's first, then each plugin's
  in plugin-name order (registration order within a plugin); when there are several
  sources each gets a ``── label ──`` header line.
* :func:`merge_targets` — go-to-definition targets: the language server's first, then the
  plugins' in the same order; the same path + line once (the first wins; it takes a later
  duplicate's title when it has none).
* :func:`is_stale` — an answer is shown only while the request's :class:`Stamp` (view,
  text version, caret or mouse position) still holds.
* :func:`check_timeout` — a provider's timeout, validated.
"""

from __future__ import annotations

import posixpath
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from untitled3000.core.globs import compile_glob
from untitled3000.core.paths import rel_under

HOVER_TIMEOUT_S = 1.0
DEFINITION_TIMEOUT_S = 2.0
SLOW_SYNC_MS = 50  # a synchronous provider slower than this gets a warning in the Plugins log
LSP_LABEL = "Language server"


# -- selectors -----------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class Selector:
    """The files a provider applies to (``None`` = no restriction)."""

    syntaxes: tuple[str, ...] | None = None
    globs: tuple[str, ...] | None = None


def _names(what: str, value: Any) -> tuple[str, ...] | None:
    if value is None:
        return None
    if isinstance(value, str) or not all(isinstance(x, str) for x in value):
        example = '["python"]' if what == "syntaxes" else '["*.html"]'
        raise TypeError(f"{what} must be a list of strings, e.g. {example}")
    out = tuple(value)
    if not out:
        raise ValueError(f"{what} is empty (None = every file)")
    if any(not x.strip() for x in out):
        raise ValueError(f"{what} contains an empty string")
    return out


def make_selector(syntaxes: Any = None, globs: Any = None) -> Selector:
    """A validated :class:`Selector`: lists (or tuples) of non-empty strings or None.
    ``TypeError`` for a bare string or a non-string item, ``ValueError`` for an empty list
    or an empty string."""
    return Selector(_names("syntaxes", syntaxes), _names("globs", globs))


def _relative(path: str, root: str | None, case_sensitive: bool) -> str | None:
    if not root or not root.replace("\\", "/").strip("/"):
        return None
    rel = rel_under(
        path.replace("\\", "/"),
        root.replace("\\", "/"),
        windows=False,
        case_sensitive=case_sensitive,
    )
    return rel or None  # the root itself is not a file inside it


def selector_matches(
    sel: Selector,
    *,
    syntax: str,
    path: str | None,
    root: str | None = None,
    case_sensitive: bool = True,
) -> bool:
    """Does a provider with selector ``sel`` apply to a file of ``syntax`` at ``path``
    (None: untitled) in a project at ``root`` (None: no project)? See the module doc."""
    if sel.syntaxes is not None and syntax not in sel.syntaxes:
        return False
    if sel.globs is None:
        return True
    if not path:
        return False
    full = path.replace("\\", "/")
    name = full.rsplit("/", 1)[-1]
    rel = _relative(full, root, case_sensitive)
    for g in sel.globs:
        pattern = g.replace("\\", "/")
        rx = compile_glob(pattern, case_sensitive=case_sensitive)
        if "/" not in pattern:
            if rx.fullmatch(name):
                return True
        elif (rel is not None and rx.fullmatch(rel)) or rx.fullmatch(full):
            return True
    return False


def check_timeout(value: Any) -> float:
    """A provider's timeout in seconds: a positive number (``ValueError`` otherwise)."""
    if isinstance(value, bool) or not isinstance(value, int | float) or not value > 0:
        raise ValueError("timeout must be a positive number of seconds")
    if value != value or value == float("inf"):
        raise ValueError("timeout must be a positive number of seconds")
    return float(value)


# -- hover ---------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class HoverPart:
    """One plugin's hover, already converted to plain text."""

    plugin: str  # sorts the parts
    text: str
    label: str = ""  # shown in the header ("" = the plugin name)
    seq: int = 0  # registration order of the provider


def merge_hovers(lsp: str, parts: Sequence[HoverPart]) -> str:
    """The hover text of the language server (``lsp``, "" = none) and the plugins'.
    Blank texts are left out; "" when nothing is left (module doc)."""
    sources: list[tuple[str, str]] = []
    if lsp.strip():
        sources.append((LSP_LABEL, lsp.strip("\n")))
    for p in sorted(parts, key=lambda p: (p.plugin, p.seq)):
        if p.text.strip():
            sources.append((p.label or p.plugin, p.text.strip("\n")))
    if not sources:
        return ""
    if len(sources) == 1:
        return sources[0][1]
    return "\n\n".join(f"── {label} ──\n{text}" for label, text in sources)


# -- definitions ---------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class Target:
    """A go-to-definition target: ``line`` 0-based; ``column`` in the unit of its source
    (the editor keeps the details in ``payload``); ``plugin`` "" = the language server."""

    path: str
    line: int
    column: int = 0
    title: str | None = None
    plugin: str = ""
    seq: int = 0
    payload: Any = field(default=None, compare=False)


def _path_key(path: str, case_sensitive: bool) -> str:
    p = posixpath.normpath(path.replace("\\", "/"))
    return p if case_sensitive else p.casefold()


def merge_targets(
    lsp: Sequence[Target], plugins: Sequence[Target], *, case_sensitive: bool = True
) -> list[Target]:
    """The union of the language server's targets and the plugins' (module doc)."""
    ordered = [*lsp, *sorted(plugins, key=lambda t: (t.plugin, t.seq))]  # stable sort
    out: list[Target] = []
    seen: dict[tuple[str, int], int] = {}
    for t in ordered:
        key = (_path_key(t.path, case_sensitive), t.line)
        i = seen.get(key)
        if i is None:
            seen[key] = len(out)
            out.append(t)
        elif out[i].title is None and t.title:
            out[i] = replace(out[i], title=t.title)
    return out


# -- staleness -----------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class Stamp:
    """What a request was made for: the tab, its text version (a counter of edits) and the
    ``anchor`` — the caret (a command) or the mouse's dwell count (hovering)."""

    view: int
    version: int
    anchor: int


def is_stale(start: Stamp, now: Stamp) -> bool:
    """The answer to a request made at ``start`` must be dropped: another tab, the text
    changed, the caret or the mouse moved."""
    return start != now
