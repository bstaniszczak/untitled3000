r"""Finding programs on ``PATH`` without the current directory.

On Windows ``shutil.which`` (and ``CreateProcess`` for a bare program name) look in the
*current directory* before ``PATH`` — even ``shutil.which(name, path=…)`` does, unless the
environment variable ``NoDefaultCurrentDirectoryInExePath`` is set. Started inside a folder
(``untitled3000 .``) the editor would then run a ``git.exe`` / ``rg.exe`` / ``git.cmd`` that
folder ships. :func:`which` never does: it searches only the absolute directories of
``PATH`` (relative entries such as ``.`` are skipped too) and always returns an absolute
path, so every process the editor starts gets an absolute program path.

At startup the editor also sets ``NoDefaultCurrentDirectoryInExePath`` and leaves its start
directory (``__main__.main``) — belt and braces for code that still uses ``shutil.which`` or
passes a bare name to a child process.

Blocking (file checks), no wx.
"""

from __future__ import annotations

import os
import sys

IS_WINDOWS = sys.platform == "win32"
_DEFAULT_PATHEXT = ".COM;.EXE;.BAT;.CMD"


def _extensions(name: str) -> list[str]:
    if not IS_WINDOWS:
        return [""]
    exts = [e for e in os.environ.get("PATHEXT", _DEFAULT_PATHEXT).split(os.pathsep) if e]
    lower = name.lower()
    if any(lower.endswith(e.lower()) for e in exts):
        return ["", *exts]  # "git.exe" as is first, like shutil.which
    return exts


def _is_program(p: str) -> bool:
    return os.path.isfile(p) and (IS_WINDOWS or os.access(p, os.X_OK))


def which(name: str, path: str | None = None) -> str | None:
    """Absolute path of the program ``name`` found in the absolute directories of ``path``
    (default: ``PATH``), None when not found. A ``name`` with a directory part is checked as
    is (made absolute); never the current directory otherwise."""
    if not name:
        return None
    if os.path.dirname(name):
        for ext in _extensions(name):
            if _is_program(name + ext):
                return os.path.abspath(name + ext)
        return None
    search = os.environ.get("PATH", os.defpath) if path is None else path
    for d in search.split(os.pathsep):
        d = d.strip().strip('"')
        if not d or not os.path.isabs(d):
            continue  # "." or another relative entry: the current directory again
        for ext in _extensions(name):
            candidate = os.path.join(d, name + ext)
            if _is_program(candidate):
                return candidate
    return None


def absolute_program(found: str | None) -> str | None:
    """``found`` (a lookup's result) when it is an absolute path, else None — a relative
    result means the current directory was searched."""
    if found and os.path.isabs(found):
        return found
    return None
