"""Architecture guard: core/ and services/ must import without wx."""

from __future__ import annotations

import ast
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

SCRIPT = r"""
import importlib, pkgutil, sys

class BlockWx:
    def find_spec(self, name, path=None, target=None):
        if name == "wx" or name.startswith("wx."):
            raise ImportError("wx is forbidden in core/services: " + name)
        return None

sys.meta_path.insert(0, BlockWx())
import untitled3000.core, untitled3000.services
for pkg in (untitled3000.core, untitled3000.services):
    for m in pkgutil.walk_packages(pkg.__path__, pkg.__name__ + "."):
        importlib.import_module(m.name)
print("ok")
"""


def test_core_and_services_do_not_import_wx() -> None:
    r = subprocess.run([sys.executable, "-c", SCRIPT], capture_output=True, text=True, check=False)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "ok"


# -- static import guards (AST over every import node, also inside functions) --------------------

SRC = Path(__file__).resolve().parents[1] / "src" / "untitled3000"

# OS-specific modules: only untitled3000/platform/ may import them (CLAUDE.md "Rules")
OS_MODULES = {
    "ctypes",
    "winreg",
    "msvcrt",
    "_winapi",
    "fcntl",
    "termios",
    "pty",
    "resource",
    "pwd",
    "grp",
    "pythoncom",
}
OS_PREFIXES = ("win32", "pywin")
# (file relative to src/untitled3000 with "/", module) -> reason
OS_ALLOWED = {
    (
        "api/backend_runtime/__main__.py",
        "msvcrt",
    ): "stand-alone stdlib-only script run by a plugin backend's own interpreter; it cannot "
    "import untitled3000.platform (binary mode of the protocol pipes on Windows)",
}


def imported_modules(path: Path) -> list[tuple[int, str]]:
    """``(line, dotted module)`` of every import node in ``path`` (relative imports resolved
    to ``"." * level + module``)."""
    found: list[tuple[int, str]] = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found += [(node.lineno, a.name) for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            found.append((node.lineno, "." * node.level + (node.module or "")))
    return found


def _violations(package: str, forbidden: Callable[[str], bool]) -> list[str]:
    bad = []
    for path in sorted((SRC / package).rglob("*.py")):
        bad += [
            f"{path.relative_to(SRC).as_posix()}:{line}: {mod}"
            for line, mod in imported_modules(path)
            if forbidden(mod)
        ]
    return bad


def _is_wx(mod: str) -> bool:
    return mod == "wx" or mod.startswith("wx.")


def test_no_wx_import_anywhere_in_core_services_api_platform() -> None:
    # also function-level and TYPE_CHECKING imports: the subprocess test above only sees
    # what runs at import time
    bad = [v for pkg in ("core", "services", "api", "platform") for v in _violations(pkg, _is_wx)]
    assert not bad, "wx is only for ui/ and __main__:\n" + "\n".join(bad)


def test_core_does_not_import_services_or_ui() -> None:
    def forbidden(mod: str) -> bool:
        return mod.startswith(("untitled3000.services", "untitled3000.ui"))

    bad = _violations("core", forbidden)
    assert not bad, "core is the bottom layer:\n" + "\n".join(bad)


def test_os_specific_modules_only_in_platform() -> None:
    bad = []
    for path in sorted(SRC.rglob("*.py")):
        rel = path.relative_to(SRC).as_posix()
        if rel.startswith("platform/"):
            continue
        for line, mod in imported_modules(path):
            top = mod.split(".")[0]
            if (top in OS_MODULES or top.startswith(OS_PREFIXES)) and (rel, top) not in OS_ALLOWED:
                bad.append(f"{rel}:{line}: {mod}")
    assert not bad, "OS-specific APIs belong in untitled3000/platform/:\n" + "\n".join(bad)


# OS-only attributes of the ``os`` module: calling them outside platform/ breaks the other OSes
OS_ONLY_OS_ATTRS = {"startfile", "getuid", "geteuid", "getgid", "fork", "setsid", "getpgid"}


def test_os_only_os_calls_only_in_platform() -> None:
    bad = []
    for path in sorted(SRC.rglob("*.py")):
        rel = path.relative_to(SRC).as_posix()
        if rel.startswith("platform/"):
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (
                isinstance(node, ast.Attribute)
                and node.attr in OS_ONLY_OS_ATTRS
                and isinstance(node.value, ast.Name)
                and node.value.id == "os"
            ):
                bad.append(f"{rel}:{node.lineno}: os.{node.attr}")
    assert not bad, "OS-specific calls belong in untitled3000/platform/:\n" + "\n".join(bad)
