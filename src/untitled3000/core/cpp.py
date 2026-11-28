"""C / C++ project helpers: ``compile_commands.json`` discovery, header ↔ source pairs.

``compile_commands.json`` (the "compilation database", written by CMake with
``-DCMAKE_EXPORT_COMPILE_COMMANDS=ON``, Meson, ``bear``, ESP-IDF …) tells clangd how every
file is compiled. clangd looks for it by itself in each source file's parent folders **and
their ``build/`` subfolder**. :func:`find_compile_commands_dir` covers the usual places it does
not look — ``build/<preset>`` (``build/debug``), ``out/build/<preset>`` (Visual Studio's CMake
presets), ``cmake-build-*`` (CLion), ``builddir`` (Meson) … — and returns the newest one; the
clangd spec then passes it as ``--compile-commands-dir`` (``services/lsp/servers.py``).

:func:`counterpart_candidates` is the client-side fallback of "switch header / source" when
no language server answers ``textDocument/switchSourceHeader``.

Pure: only ``pathlib`` (a bounded number of ``stat`` / ``iterdir`` calls).
"""

from __future__ import annotations

import contextlib
import os
from pathlib import Path

COMPILE_COMMANDS = "compile_commands.json"
COMPILE_FLAGS = "compile_flags.txt"
# folders (relative to the project) whose direct subfolders may hold a build tree
_BUILD_PARENTS = ("build", "out/build", "out", "builds")
# folders (or name prefixes, ending with "*") that are a build tree themselves
_BUILD_DIRS = ("cmake-build-*", "builddir", "_build", "bld", "Debug", "Release", ".build")

HEADER_EXTS = (".h", ".hh", ".hpp", ".hxx", ".h++", ".inl", ".ipp", ".tpp")
SOURCE_EXTS = (".c", ".cc", ".cpp", ".cxx", ".c++", ".cp", ".m", ".mm", ".cu", ".ino")
# sibling folder names: a header in include/ ↔ its source in src/ (and the like)
_PAIRED_DIRS = (("include", "src"), ("inc", "src"), ("include", "source"), ("public", "private"))


def clangd_finds_itself(root: Path) -> bool:
    """True when clangd finds the project's compilation database without help."""
    return any(
        (root / p).is_file() for p in (COMPILE_COMMANDS, f"build/{COMPILE_COMMANDS}", COMPILE_FLAGS)
    )


def find_compile_commands_dir(root: Path) -> Path | None:
    """The folder with the newest ``compile_commands.json`` among the usual build trees that
    clangd does not search (see the module doc); ``None`` when clangd finds one by itself
    or there is none."""
    if clangd_finds_itself(root):
        return None
    candidates: list[Path] = []
    for parent in _BUILD_PARENTS:
        d = root / parent
        try:
            children = [c for c in d.iterdir() if c.is_dir()] if d.is_dir() else []
        except OSError:
            children = []
        candidates += children
    for pattern in _BUILD_DIRS:
        if pattern.endswith("*"):
            with contextlib.suppress(OSError):
                candidates += [c for c in root.glob(pattern) if c.is_dir()]
        else:
            candidates.append(root / pattern)
    best: tuple[float, Path] | None = None
    for d in candidates:
        f = d / COMPILE_COMMANDS
        try:
            mtime = f.stat().st_mtime
        except OSError:
            continue
        if best is None or mtime > best[0]:
            best = (mtime, d)
    return best[1] if best is not None else None


_PROJECT_MARKERS = ("CMakeLists.txt", "meson.build", COMPILE_COMMANDS, COMPILE_FLAGS, ".clangd")


def is_cpp_project(root: Path) -> bool:
    """A C / C++ project: a CMake / Meson file, a compilation database, a ``.clangd`` file, or
    C / C++ sources directly in the root or in ``src/`` (a few ``stat`` / ``iterdir`` calls)."""
    if any((root / m).exists() for m in _PROJECT_MARKERS):
        return True
    if (root / "build" / COMPILE_COMMANDS).is_file():
        return True
    for d in (root, root / "src", root / "main"):
        try:
            if any(is_source(p) and p.suffix.lower() not in (".m", ".mm") for p in d.iterdir()):
                return True
        except OSError:
            continue
    return False


def guess_program(root: Path) -> str:
    """The executable a C / C++ project most likely builds, relative to ``root`` with ``/``
    (the newest program in ``build/`` or a build tree inside it, ``out/build/*``,
    ``cmake-build-*``); else ``build/<folder name>[.exe]``."""
    dirs = [root / "build"]
    for parent in ("build", "out/build"):
        with contextlib.suppress(OSError):
            dirs += [c for c in (root / parent).iterdir() if c.is_dir()]
    with contextlib.suppress(OSError):
        dirs += [c for c in root.glob("cmake-build-*") if c.is_dir()]
    best: tuple[float, Path] | None = None
    for d in dirs:
        try:
            entries = list(d.iterdir())
        except OSError:
            continue
        for f in entries:
            if not _is_program(f):
                continue
            try:
                mtime = f.stat().st_mtime
            except OSError:
                continue
            if best is None or mtime > best[0]:
                best = (mtime, f)
    if best is not None:
        return best[1].relative_to(root).as_posix()
    return f"build/{root.name}{'.exe' if os.name == 'nt' else ''}"


def _is_program(f: Path) -> bool:
    if os.name == "nt":
        return f.suffix.lower() == ".exe" and f.is_file()
    return f.suffix == "" and f.is_file() and os.access(f, os.X_OK) and not f.name.startswith(".")


def is_header(path: str | Path) -> bool:
    return Path(path).suffix.lower() in HEADER_EXTS


def is_source(path: str | Path) -> bool:
    return Path(path).suffix.lower() in SOURCE_EXTS


def counterpart_candidates(path: str | Path) -> list[Path]:
    """Files that may be the header of a source (or the source of a header), best first:
    the same name with the other kind's extensions in the same folder, then in the paired
    sibling folder (``include`` ↔ ``src``). Not checked for existence."""
    p = Path(path)
    ext = p.suffix.lower()
    if ext in HEADER_EXTS:
        exts = SOURCE_EXTS
    elif ext in SOURCE_EXTS:
        exts = HEADER_EXTS
    else:
        return []
    folders = [p.parent]
    parent_name = p.parent.name.lower()
    for a, b in _PAIRED_DIRS:
        other = b if parent_name == a else a if parent_name == b else None
        if other is not None:
            folders.append(p.parent.parent / other)
    return [folder / (p.stem + e) for folder in folders for e in exts]


def find_counterpart(path: str | Path) -> Path | None:
    """The first existing :func:`counterpart_candidates` entry (blocking: stats files)."""
    return next((c for c in counterpart_candidates(path) if c.is_file()), None)
