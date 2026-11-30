"""The plugin import rule (v1): only the standard library and ``untitled3000.api``.

Plugins run inside the editor's process; importing editor internals (``untitled3000.ui``,
``untitled3000.core`` …) or ``wx`` would tie them to code that changes without notice
(ARCHITECTURE §10). Packages from PyPI come from the plugin's own environment
(``requires`` in ``plugin.json``): the callers allow their import names through ``own``.
The rule is
checked statically (AST, nothing is imported): a lint test fails for built-in plugins, the
plugin host logs a warning for user plugins.

Allowed: stdlib modules (``sys.stdlib_module_names``), ``untitled3000.api`` (and its
submodules) and relative imports (``from . import helpers`` — a plugin's folder is a
package, never on ``sys.path``, so its own modules are imported relatively). ``own`` lets a
caller allow more top-level names.
"""

from __future__ import annotations

import ast
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

API_MODULE = "untitled3000.api"
_STDLIB = frozenset(sys.stdlib_module_names)


@dataclass(frozen=True, slots=True)
class ForbiddenImport:
    file: Path
    line: int
    module: str

    def __str__(self) -> str:
        return f"{self.file.name}:{self.line}: imports {self.module!r}"


def is_allowed(module: str, own: Iterable[str] = ()) -> bool:
    top = module.split(".", 1)[0]
    if module == API_MODULE or module.startswith(API_MODULE + "."):
        return True
    if top == "untitled3000":
        # ``import untitled3000`` alone (for ``untitled3000.api``) is fine; other parts not
        return module == "untitled3000"
    return top in _STDLIB or top in set(own)


def scan_source(source: str, file: Path, own: Iterable[str] = ()) -> list[ForbiddenImport]:
    """Forbidden imports in ``source``; a syntax error is reported as ``<syntax error>``."""
    own = frozenset(own)
    try:
        tree = ast.parse(source, filename=str(file))
    except SyntaxError as e:
        return [ForbiddenImport(file, e.lineno or 0, "<syntax error>")]
    out: list[ForbiddenImport] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if not is_allowed(alias.name, own):
                    out.append(ForbiddenImport(file, node.lineno, alias.name))
        elif isinstance(node, ast.ImportFrom):
            if node.level:  # relative: inside the plugin
                continue
            mod = node.module or ""
            if mod == "untitled3000":
                for alias in node.names:
                    if alias.name != "api":
                        out.append(ForbiddenImport(file, node.lineno, f"untitled3000.{alias.name}"))
            elif not is_allowed(mod, own):
                out.append(ForbiddenImport(file, node.lineno, mod))
    return sorted(out, key=lambda f: (str(f.file), f.line))


def scan_plugin(
    plugin_dir: Path, own: Iterable[str] = (), skip: Iterable[str] = ()
) -> list[ForbiddenImport]:
    """Forbidden imports in every ``*.py`` file of a plugin folder (blocking file I/O);
    ``own``: more allowed top-level names (the packages of the plugin's environment);
    ``skip``: top-level packages / modules of the folder that never run in the editor —
    its backends (``plugin.json`` ``backends``: they run in their own Python process and
    may import anything there)."""
    skipped = frozenset(skip)
    out: list[ForbiddenImport] = []
    for f in sorted(plugin_dir.rglob("*.py")):
        rel = f.relative_to(plugin_dir).parts
        if any(part.startswith(".") or part == "__pycache__" for part in rel):
            continue
        top = rel[0] if len(rel) > 1 else f.stem
        if top in skipped:
            continue
        try:
            text = f.read_text(encoding="utf-8")
        except OSError, UnicodeDecodeError:
            continue
        out.extend(scan_source(text, f, own))
    return out
