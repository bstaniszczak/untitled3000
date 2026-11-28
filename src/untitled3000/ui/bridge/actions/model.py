"""The pure part of the Claude actions (no wx): what the code "at the caret" is, prompt
presets and their placeholders, the prompt history, which Claude Code gets the prompt.

* :class:`ActionScope` — the code an action is about: the selection, else the innermost
  function / method / class (from the document symbols: the language server's
  ``documentSymbol``, else our own outline for Python / Markdown) containing the caret,
  else the caret's line. :func:`make_scope` builds it; its :meth:`~ActionScope.placeholders`
  fill the templates.
* :class:`PromptPreset` / :func:`parse_presets` — the ``claude.prompt_presets`` setting;
  :func:`fill_template` replaces ``{symbol}``, ``{kind}``, ``{path}``, ``{lines}``,
  ``{language}``, ``{selection}`` and ``{target}`` (other braces stay as they are).
* :class:`PromptHistory` — Up / Down in the prompt box.
* :func:`pick_target` — the Claude Code of the project that gets the prompt.

Lines in a scope are 0-based and inclusive (``line_start`` … ``line_end``) — what
``claude_bridge.at_mention`` receives; ``{lines}`` shows them 1-based like the gutter.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from untitled3000.core.paths import normalize_path
from untitled3000.core.symbols import Symbol, SymbolKind, symbol_path_at
from untitled3000.core.textpos import Pos, Span
from untitled3000.platform import IS_WINDOWS

if TYPE_CHECKING:
    from untitled3000.core.claude_target import ClaudeTarget

#: Symbols an action can be about (a block of code with a body), innermost wins.
BLOCK_KINDS = frozenset(
    {
        SymbolKind.NAMESPACE,
        SymbolKind.CLASS,
        SymbolKind.METHOD,
        SymbolKind.PROPERTY,
        SymbolKind.CONSTRUCTOR,
        SymbolKind.ENUM,
        SymbolKind.INTERFACE,
        SymbolKind.FUNCTION,
        SymbolKind.STRUCT,
    }
)
#: Markdown headings come as String symbols (like VS Code); the range is the section.
MARKDOWN_SECTION = SymbolKind.STRING

PLACEHOLDERS = ("symbol", "kind", "path", "lines", "language", "selection", "target")
_PLACEHOLDER = re.compile(r"\{(" + "|".join(PLACEHOLDERS) + r")\}")

type ScopeSource = Literal["selection", "symbol", "line"]


# == scope ===================================================================================
@dataclass(frozen=True, slots=True)
class ActionScope:
    """The code an action is about.

    * ``source`` — ``selection`` | ``symbol`` | ``line`` (no selection, no symbol);
    * ``path`` — the file (editor path); ``display_path`` — relative to the project
      (``/`` separators), else the full path;
    * ``line_start`` / ``line_end`` — 0-based, inclusive;
    * ``symbol`` / ``kind`` — qualified name and kind (``method``, ``class``, ``section`` …)
      of the symbol, for a selection the symbol around it (both empty when there is none);
    * ``text`` — the selected text, else the symbol's (or the line's) source.
    """

    source: ScopeSource
    path: Path | None
    display_path: str
    language: str
    line_start: int
    line_end: int
    symbol: str = ""
    kind: str = ""
    text: str = ""

    @property
    def lines(self) -> str:
        """1-based, as in the gutter: ``"12"`` or ``"12-30"``."""
        a, b = self.line_start + 1, self.line_end + 1
        return str(a) if a == b else f"{a}-{b}"

    @property
    def target(self) -> str:
        """What the prompt is about, in words: "the method `Shape.area`", "the selected
        code in the class `Shape`", "the code at line 12"."""
        named = f"the {self.kind} `{self.symbol}`" if self.symbol else ""
        if self.source == "symbol":
            return named
        if self.source == "selection":
            return f"the selected code in {named}" if named else "the selected code"
        return f"the code at line {self.lines}"

    @property
    def summary(self) -> str:
        """One line for the prompt box: "the method `Shape.area` — shapes/geometry.py:12-30"."""
        return f"{self.target} — {self.display_path}:{self.lines}"

    def placeholders(self) -> dict[str, str]:
        return {
            "symbol": self.symbol,
            "kind": self.kind,
            "path": self.display_path,
            "lines": self.lines,
            "language": self.language,
            "selection": self.text,
            "target": self.target,
        }


def kind_name(symbol: Symbol) -> str:
    if symbol.kind == MARKDOWN_SECTION:
        return "section"
    return symbol.kind_label.replace("_", " ")


def block_symbol(
    symbols: Sequence[Symbol], pos: Pos, *, language: str = "", end: Pos | None = None
) -> Symbol | None:
    """The innermost function / method / class … containing ``pos`` (and ``end``, for a
    selection); for Markdown the innermost section."""
    kinds = {MARKDOWN_SECTION} if language == "markdown" else BLOCK_KINDS
    best: Symbol | None = None
    for s in symbol_path_at(symbols, pos):
        if s.kind in kinds and (end is None or end <= s.range.end):
            best = s
    return best


def span_lines(span: Span) -> tuple[int, int]:
    """0-based inclusive lines of a half-open span (an end at column 0 of a later line —
    a selection of whole lines — does not count that line)."""
    start, end = span
    last = end.line - 1 if end.col == 0 and end.line > start.line else end.line
    return start.line, max(start.line, last)


def relative_display(path: Path | None, project_root: Path | None) -> str:
    """``path`` relative to the project (``/`` separators), else the whole path."""
    if path is None:
        return "untitled"
    full = str(normalize_path(path))
    if project_root is not None:
        root = str(normalize_path(project_root))
        prefix = root if root.endswith(os.sep) else root + os.sep
        head = full[: len(prefix)]
        if (head.casefold() == prefix.casefold()) if IS_WINDOWS else head == prefix:
            return full[len(prefix) :].replace("\\", "/")
    return full


def make_scope(
    *,
    path: Path | None,
    project_root: Path | None,
    language: str,
    symbols: Sequence[Symbol],
    caret: Pos,
    selection: Span | None = None,
    selected_text: str = "",
    lines_text: Callable[[int, int], str] = lambda a, b: "",
) -> ActionScope:
    """The scope at ``caret``: a non-empty ``selection`` (with the symbol around it), else
    the innermost block symbol containing the caret, else the caret's line.
    ``lines_text(first, last)`` returns the source of those lines (0-based, inclusive)."""
    shown = relative_display(path, project_root)
    if selection is not None and not selection.empty:
        sym = block_symbol(symbols, selection.start, language=language, end=selection.end)
        a, b = span_lines(selection)
        return ActionScope(
            "selection",
            path,
            shown,
            language,
            a,
            b,
            sym.qualified if sym else "",
            kind_name(sym) if sym else "",
            selected_text,
        )
    sym = block_symbol(symbols, caret, language=language)
    if sym is not None:
        a, b = span_lines(sym.range)
        return ActionScope(
            "symbol", path, shown, language, a, b, sym.qualified, kind_name(sym), lines_text(a, b)
        )
    line = caret.line
    return ActionScope("line", path, shown, language, line, line, text=lines_text(line, line))


# == presets =================================================================================
@dataclass(frozen=True, slots=True)
class PromptPreset:
    name: str
    template: str


def parse_presets(value: object) -> list[PromptPreset]:
    """``claude.prompt_presets`` → presets, in order; entries without a non-empty ``name``
    and ``template`` string are skipped, a repeated name keeps the first one."""
    out: list[PromptPreset] = []
    seen: set[str] = set()
    if not isinstance(value, list):
        return out
    for item in value:
        if not isinstance(item, dict):
            continue
        name, template = item.get("name"), item.get("template")
        if not isinstance(name, str) or not isinstance(template, str):
            continue
        name, template = name.strip(), template.strip()
        if not name or not template or name.casefold() in seen:
            continue
        seen.add(name.casefold())
        out.append(PromptPreset(name, template))
    return out


def find_preset(presets: Sequence[PromptPreset], name: str) -> PromptPreset | None:
    key = name.strip().casefold()
    return next((p for p in presets if p.name.casefold() == key), None)


def fill_template(template: str, scope: ActionScope) -> str:
    """Replace the known ``{placeholders}``; anything else in braces stays as typed."""
    values = scope.placeholders()
    return _PLACEHOLDER.sub(lambda m: values[m.group(1)], template)


# == history =================================================================================
class PromptHistory:
    """Prompts sent from the prompt box, oldest first; :meth:`older` / :meth:`newer` walk
    it like a shell (the text being typed comes back after the newest entry)."""

    def __init__(self, limit: int = 50) -> None:
        self.limit = limit
        self.items: list[str] = []
        self._pos: int | None = None  # index while browsing
        self._draft = ""

    def add(self, text: str) -> None:
        text = text.strip()
        self.reset()
        if not text:
            return
        if text in self.items:
            self.items.remove(text)
        self.items.append(text)
        del self.items[: max(0, len(self.items) - self.limit)]

    def reset(self) -> None:
        self._pos = None
        self._draft = ""

    def older(self, current: str) -> str | None:
        """The previous entry (``None``: nothing older)."""
        if not self.items:
            return None
        if self._pos is None:
            self._draft = current
            self._pos = len(self.items)
        if self._pos == 0:
            return None
        self._pos -= 1
        return self.items[self._pos]

    def newer(self) -> str | None:
        """The next entry, the draft after the newest one (``None``: not browsing)."""
        if self._pos is None:
            return None
        self._pos += 1
        if self._pos >= len(self.items):
            draft = self._draft
            self.reset()
            return draft
        return self.items[self._pos]


# == targets =================================================================================
def pick_target(targets: Sequence[ClaudeTarget], last_id: str | None) -> ClaudeTarget | None:
    """The target to use without asking: the one used last (still running), else the only
    one; ``None`` when there is none or the choice is not obvious (several)."""
    if last_id is not None:
        for t in targets:
            if t.terminal_id == last_id:
                return t
    return targets[0] if len(targets) == 1 else None


def target_label(target: ClaudeTarget) -> str:
    where = f" (WSL {target.distro})" if target.kind == "wsl" and target.distro else ""
    return f"Claude Code in terminal {target.terminal_id}{where}"
