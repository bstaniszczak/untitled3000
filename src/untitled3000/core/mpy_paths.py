"""Device paths of a MicroPython board and their mapping to files of the project.

Board paths are POSIX-like (``/``, ``/lib/foo.py``); MicroPython prints *relative* names for
modules found through ``sys.path`` entry ``''`` (``main.py``) and ``<stdin>`` for code sent
over the REPL. :class:`DevicePathMapper` connects them with the local sync root:

    device /lib/x.py  <->  <local_root>/lib/x.py     (device_root "/")
    device <stdin>    -->  the file being run         (stdin_path)

Pure; no I/O except the optional ``must_exist`` checks.
"""

from __future__ import annotations

import os
import posixpath
from dataclasses import dataclass, replace
from pathlib import Path

from untitled3000.core.paths import safe_join

PSEUDO_FILES = frozenset({"<stdin>", "<string>", "<input>"})


def normpath(path: str, cwd: str = "/") -> str:
    """Absolute, normalised board path (``lib//a/../b.py`` → ``/lib/b.py``)."""
    path = path.replace("\\", "/")
    if not path.startswith("/"):
        path = posixpath.join(cwd if cwd.startswith("/") else "/" + cwd, path)
    out = posixpath.normpath(path)
    if out.startswith("//"):
        out = "/" + out.lstrip("/")
    return out


def join(*parts: str) -> str:
    """Join board path parts (the first one should be absolute)."""
    out = ""
    for p in parts:
        if not p:
            continue
        p = p.replace("\\", "/")
        out = p if p.startswith("/") or not out else out.rstrip("/") + "/" + p
    return normpath(out or "/")


def relative_to(path: str, root: str) -> str | None:
    """``path`` relative to board directory ``root`` (``""`` for the root itself), or None
    when it is outside."""
    path, root = normpath(path), normpath(root)
    if root == "/":
        return path.lstrip("/")
    if path == root:
        return ""
    if path.startswith(root + "/"):
        return path[len(root) + 1 :]
    return None


def parent(path: str) -> str:
    return posixpath.dirname(normpath(path)) or "/"


@dataclass(frozen=True, slots=True)
class DevicePathMapper:
    """Maps board paths to local files and back.

    ``local_root``: the local folder that mirrors ``device_root`` (the sync root).
    ``stdin_path``: the local file whose source was sent to the board (``<stdin>`` frames).
    ``device_cwd``: where relative board names are resolved (MicroPython's default ``/``).
    """

    local_root: Path | None = None
    device_root: str = "/"
    stdin_path: Path | None = None
    device_cwd: str = "/"

    def with_stdin(self, path: Path | None) -> DevicePathMapper:
        return replace(self, stdin_path=path)

    def to_local(self, device_file: str, *, must_exist: bool = False) -> Path | None:
        """Local file for a name printed by the board; None when it has no local copy."""
        name = device_file.strip()
        if name in PSEUDO_FILES:
            target = self.stdin_path
        elif not name or name.startswith("<"):
            target = None  # <frozen>, <module> …
        elif self.local_root is None:
            target = None
        else:
            rel = relative_to(normpath(name, self.device_cwd), self.device_root)
            # safe_join: a board name like "C:x" or "\\host\s" must not leave local_root
            target = None if not rel else safe_join(self.local_root, rel)
        if target is not None and must_exist and not target.is_file():
            return None
        return target

    def to_device(self, local: str | os.PathLike[str]) -> str | None:
        """Board path for a local file inside ``local_root`` (None outside it)."""
        if self.local_root is None:
            return None
        root = os.path.normcase(os.path.abspath(self.local_root))
        p = os.path.abspath(os.fspath(local))
        try:
            rel = os.path.relpath(p, os.path.abspath(self.local_root))
        except ValueError:  # another drive
            return None
        if rel == "." or rel.startswith(".."):
            return None
        if not os.path.normcase(p).startswith(root):
            return None
        return join(self.device_root, rel.replace(os.sep, "/"))
