"""Finding native toolchain programs: LLVM (clangd, lldb-dap), gdb, and what lldb needs.

:func:`find_program` is the one lookup used for clangd (``services/lsp/servers.py``) and the
native debug adapters (``services/dap/native.py``). First hit wins:

1. a configured path (a setting / launch key): a path with a directory part is used as is
   (relative → the project), a bare name is looked up on ``PATH``;
2. ``PATH`` (:func:`untitled3000.core.programs.which`: never the current directory);
3. the well-known install folders of the toolchain (:func:`llvm_bin_dirs`): the official
   LLVM installer on Windows (``%ProgramFiles%\\LLVM\\bin``), Scoop, Homebrew's keg-only
   ``llvm``, Xcode / Command Line Tools, Debian/Ubuntu ``/usr/lib/llvm-N/bin`` (newest first).

**lldb and Python on Windows.** The LLVM Windows release links ``liblldb.dll`` against a
specific CPython DLL (LLVM 21: ``python310.dll``); without it on the DLL search path
``lldb-dap.exe`` does not start at all (exit 0xC0000135, "DLL not found").
:func:`pe_imports` reads the DLL names a PE file imports (pure Python, a few KB read) and
:func:`find_dll_dir` searches the usual CPython install folders for that DLL, so the adapter
can put its folder on the adapter's ``PATH``.

No ``wx``, no OS APIs: only paths, environment variables and file reads.
"""

from __future__ import annotations

import os
import re
import struct
import sys
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import BinaryIO

from untitled3000.core import programs

IS_WINDOWS = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"
EXE_SUFFIX = ".exe" if IS_WINDOWS else ""
_PYTHON_DLL = re.compile(r"^python3(\d+)\.dll$", re.IGNORECASE)


def llvm_bin_dirs(env: Mapping[str, str] | None = None) -> list[Path]:
    """Folders where an LLVM installation usually puts its programs (existing ones only)."""
    env = os.environ if env is None else env
    dirs: list[Path] = []
    if IS_WINDOWS:
        for var in ("ProgramFiles", "ProgramW6432", "ProgramFiles(x86)"):
            base = env.get(var)
            if base:
                dirs.append(Path(base) / "LLVM" / "bin")
        local = env.get("LOCALAPPDATA")
        if local:
            dirs.append(Path(local) / "Programs" / "LLVM" / "bin")
        home = env.get("USERPROFILE")
        if home:
            dirs.append(Path(home) / "scoop" / "apps" / "llvm" / "current" / "bin")
        dirs.append(Path("C:/Program Files/LLVM/bin"))
    elif IS_MAC:
        dirs += [
            Path("/opt/homebrew/opt/llvm/bin"),
            Path("/usr/local/opt/llvm/bin"),
            Path("/Applications/Xcode.app/Contents/Developer/usr/bin"),
            Path("/Library/Developer/CommandLineTools/usr/bin"),
        ]
    else:
        dirs += _versioned_dirs(Path("/usr/lib"), "llvm-", "bin")
        dirs.append(Path("/usr/local/bin"))
    seen: set[str] = set()
    out: list[Path] = []
    for d in dirs:
        key = os.path.normcase(str(d))
        if key not in seen and d.is_dir():
            seen.add(key)
            out.append(d)
    return out


def _versioned_dirs(parent: Path, prefix: str, sub: str) -> list[Path]:
    """``parent/<prefix>N/sub`` for every N, the highest version first."""
    try:
        names = [p.name for p in parent.iterdir() if p.name.startswith(prefix)]
    except OSError:
        return []

    def version(name: str) -> tuple[int, ...]:
        parts = re.findall(r"\d+", name[len(prefix) :])
        return tuple(int(p) for p in parts) or (0,)

    return [parent / n / sub for n in sorted(names, key=version, reverse=True)]


def find_program(
    names: str | Sequence[str],
    *,
    configured: str | None = None,
    root: Path | None = None,
    extra_dirs: Iterable[Path] = (),
    search_path: str | None = None,
) -> str | None:
    """The full path of the first program found (see the module doc), or ``None``.

    ``names`` are tried in order in every location (e.g. ``("lldb-dap", "lldb-vscode")``).
    ``configured`` wins and is *not* a fallback: when it is given and missing, the result is
    ``None``. ``search_path`` overrides ``PATH`` (tests)."""
    if configured:
        p = Path(os.path.expandvars(os.path.expanduser(configured)))
        if os.path.dirname(configured):
            if not p.is_absolute() and root is not None:
                p = root / p
            return programs.which(str(p))
        return programs.which(configured, path=search_path)
    wanted = [names] if isinstance(names, str) else list(names)
    for name in wanted:
        hit = programs.which(name, path=search_path)
        if hit:
            return hit
    for d in extra_dirs:
        for name in wanted:
            hit = programs.which(name, path=str(d))
            if hit:
                return hit
    return None


# == PE imports (which python3XY.dll does liblldb.dll need?) ===================================
def pe_imports(path: str | os.PathLike[str]) -> list[str]:
    """Names of the DLLs a PE file (``.exe`` / ``.dll``) imports, in file order; ``[]`` if it
    is not a readable PE file. Reads the headers and the import directory only."""
    try:
        with open(path, "rb") as f:
            return _pe_imports(f)
    except OSError, struct.error, ValueError:
        return []


def _pe_imports(fh: BinaryIO) -> list[str]:
    def read(offset: int, size: int) -> bytes:
        fh.seek(offset)
        data = fh.read(size)
        if len(data) != size:
            raise ValueError("truncated")
        return data

    if read(0, 2) != b"MZ":
        return []
    (pe,) = struct.unpack("<I", read(0x3C, 4))
    if read(pe, 4) != b"PE\0\0":
        return []
    _machine, n_sections, _t, _p, _n, opt_size, _ch = struct.unpack("<HHIIIHH", read(pe + 4, 20))
    opt = pe + 24
    (magic,) = struct.unpack("<H", read(opt, 2))
    dirs_at = opt + (112 if magic == 0x20B else 96)  # PE32+ / PE32
    import_rva, _size = struct.unpack("<II", read(dirs_at + 8, 8))  # data directory 1
    if not import_rva:
        return []
    sections: list[tuple[int, int, int]] = []  # (virtual address, virtual size, raw offset)
    sec = opt + opt_size
    for i in range(n_sections):
        raw = read(sec + 40 * i, 40)
        vsize, vaddr, rsize, rptr = struct.unpack("<IIII", raw[8:24])
        sections.append((vaddr, max(vsize, rsize), rptr))

    def offset(rva: int) -> int:
        for vaddr, size, rptr in sections:
            if vaddr <= rva < vaddr + size:
                return rva - vaddr + rptr
        raise ValueError("RVA outside the sections")

    names: list[str] = []
    at = offset(import_rva)
    for _ in range(4096):  # IMAGE_IMPORT_DESCRIPTOR array, ends with a zero entry
        entry = read(at, 20)
        _ilt, _ts, _fwd, name_rva, iat = struct.unpack("<IIIII", entry)
        if not name_rva and not iat:
            break
        fh.seek(offset(name_rva))
        raw = fh.read(256)  # a NUL-terminated name; may be near the end of the file
        if b"\0" not in raw:
            raise ValueError("unterminated DLL name")
        name = raw.split(b"\0", 1)[0]
        names.append(name.decode("ascii", "replace"))
        at += 20
    return names


def python_dll_needed(lldb_dir: Path) -> str | None:
    """``python3XY.dll`` that ``liblldb.dll`` in ``lldb_dir`` imports (Windows), else None."""
    lib = lldb_dir / "liblldb.dll"
    if not lib.is_file():
        return None
    return next((n for n in pe_imports(lib) if _PYTHON_DLL.match(n)), None)


def python_dll_dirs(dll: str, env: Mapping[str, str] | None = None) -> list[Path]:
    """Candidate folders of a CPython install that has ``dll`` (e.g. ``python310.dll``):
    the python.org installer (per user and all users), uv- and pyenv-win-managed Pythons,
    Scoop — never a folder other users can create (``C:/Python3XY``). Existing folders only;
    the DLL itself is checked by :func:`find_dll_dir`."""
    env = os.environ if env is None else env
    m = _PYTHON_DLL.match(dll)
    if m is None:
        return []
    minor = m.group(1)
    tag = f"3{minor}"  # "310"
    dotted = f"3.{minor}"  # "3.10"
    out: list[Path] = []
    local, roaming, home = env.get("LOCALAPPDATA"), env.get("APPDATA"), env.get("USERPROFILE")
    if local:
        out.append(Path(local) / "Programs" / "Python" / f"Python{tag}")
    for var in ("ProgramFiles", "ProgramW6432"):
        if env.get(var):
            out.append(Path(env[var]) / f"Python{tag}")
    # not C:/Python3XY: any user may create a folder at the root of C:, and the DLL found
    # here is loaded into lldb-dap running as this user (debug.lldb_python_dir names it)
    uv_dirs = [Path(env["UV_PYTHON_INSTALL_DIR"])] if env.get("UV_PYTHON_INSTALL_DIR") else []
    if roaming:
        uv_dirs.append(Path(roaming) / "uv" / "python")
    for d in uv_dirs:
        out += _matching(d, f"cpython-{dotted}.")
    if home:
        out += _matching(Path(home) / ".pyenv" / "pyenv-win" / "versions", f"{dotted}.")
        out.append(Path(home) / "scoop" / "apps" / f"python{tag}" / "current")
    return [d for d in out if d.is_dir()]


def _matching(parent: Path, prefix: str) -> list[Path]:
    try:
        return sorted((p for p in parent.iterdir() if p.name.startswith(prefix)), reverse=True)
    except OSError:
        return []


def find_dll_dir(
    dll: str,
    *,
    configured: str | None = None,
    search_path: str | None = None,
    env: Mapping[str, str] | None = None,
) -> tuple[Path | None, bool]:
    """Where ``dll`` is: ``(folder, on_path)``. ``on_path`` = Windows will find it anyway
    (it is in a ``PATH`` folder); else the folder must be added to the adapter's ``PATH``.
    ``configured`` (a folder) is checked first and only; ``(None, False)`` = not found."""
    if configured:
        d = Path(os.path.expandvars(os.path.expanduser(configured)))
        return (d, False) if (d / dll).is_file() else (None, False)
    env = os.environ if env is None else env
    path = env.get("PATH", "") if search_path is None else search_path
    for part in path.split(os.pathsep):
        if part and (Path(part) / dll).is_file():
            return Path(part), True
    for d in python_dll_dirs(dll, env):
        if (d / dll).is_file():
            return d, False
    return None, False
