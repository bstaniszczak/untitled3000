"""Architecture guard: the plugin API stays dependency-free and self-contained.

``untitled3000.api`` (every module under ``src/untitled3000/api/``) and the one core module it
re-exports (``core/disposable.py``) import only the standard library and each other — plus
the package ``__init__`` files Python runs on the way there (``untitled3000``,
``untitled3000.core``), which are held to the same rule. Imports are read with :mod:`ast`:
``import x``, ``from x import y``, relative imports, and imports nested in functions,
classes or ``if TYPE_CHECKING:`` blocks all count.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"
PKG = SRC / "untitled3000"
API = PKG / "api"
EXTRA = (PKG / "core" / "disposable.py", PKG / "__init__.py", PKG / "core" / "__init__.py")


def _module_name(path: Path, src: Path = SRC) -> str:
    parts = list(path.relative_to(src).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _guarded_files() -> list[Path]:
    return sorted({*API.rglob("*.py"), *EXTRA})


def _imported(path: Path, src: Path) -> list[tuple[int, str, list[str]]]:
    """``(line, module, imported names)`` for every import in the file; relative imports are
    resolved to absolute module names."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    me = _module_name(path, src)
    package = me if path.name == "__init__.py" else me.rpartition(".")[0]
    out: list[tuple[int, str, list[str]]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out.extend((node.lineno, a.name, []) for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = package.split(".")
                base = base[: len(base) - (node.level - 1)]
                module = ".".join([*base, *([node.module] if node.module else [])])
            else:
                module = node.module or ""
            out.append((node.lineno, module, [a.name for a in node.names]))
    return out


def _violations(path: Path, own: set[str], src: Path = SRC) -> list[str]:
    # every module of the editor's source tree: tells ``from pkg import submodule`` (the
    # submodule must be allowed) from ``from module import name`` (the module must be)
    modules = {_module_name(p, src) for p in (src / "untitled3000").rglob("*.py")}
    bad: list[str] = []
    for line, module, names in _imported(path, src):
        if module.partition(".")[0] in sys.stdlib_module_names:
            continue
        targets = [f"{module}.{n}" if f"{module}.{n}" in modules else module for n in names]
        if all(t in own for t in targets or [module]):
            continue
        what = f"from {module} import {', '.join(names)}" if names else f"import {module}"
        bad.append(f"{path.relative_to(src).as_posix()}:{line}: {what}")
    return bad


def test_guarded_files_exist() -> None:
    files = _guarded_files()
    assert API / "__init__.py" in files
    assert all(p.is_file() for p in files), files


def test_plugin_api_imports_only_stdlib_and_itself() -> None:
    files = _guarded_files()
    own = {_module_name(p) for p in files}
    bad = [v for p in files for v in _violations(p, own)]
    assert not bad, "the plugin API must stay dependency-free:\n" + "\n".join(bad)


def test_guard_catches_violations(tmp_path: Path) -> None:
    """The checker itself: third-party, other editor modules, nested and relative imports."""
    src = tmp_path / "src"
    for rel in (
        "untitled3000/__init__.py",
        "untitled3000/ui/__init__.py",
        "untitled3000/core/__init__.py",
        "untitled3000/core/jsonc.py",
        "untitled3000/core/disposable.py",
        "untitled3000/api/__init__.py",
        "untitled3000/api/types.py",
    ):
        (src / rel).parent.mkdir(parents=True, exist_ok=True)
        (src / rel).write_text("", encoding="utf-8")
    f = src / "untitled3000" / "api" / "bad.py"
    f.write_text(
        "import os\n"
        "from untitled3000.core.disposable import Disposable\n"
        "import wx\n"
        "def later():\n"
        "    from untitled3000.core import jsonc\n"
        "    from .. import ui\n"
        "    from . import types\n"
        "    from untitled3000 import __version__\n"
        "    import untitled3000.ui\n"
        "    from ..core import disposable\n",
        encoding="utf-8",
    )
    own = {
        "untitled3000",
        "untitled3000.core",
        "untitled3000.core.disposable",
        "untitled3000.api",
        "untitled3000.api.types",
    }
    assert _violations(f, own, src) == [
        "untitled3000/api/bad.py:3: import wx",
        "untitled3000/api/bad.py:5: from untitled3000.core import jsonc",
        "untitled3000/api/bad.py:6: from untitled3000 import ui",
        "untitled3000/api/bad.py:9: import untitled3000.ui",
    ]
