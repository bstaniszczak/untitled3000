"""Tiny OS-specific helpers behind portable functions.

The only package allowed to call OS APIs directly (ctypes/win32). Everything here must have a
sensible fallback on other platforms.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Literal

IS_WINDOWS = sys.platform == "win32"
IS_MACOS = sys.platform == "darwin"
IS_LINUX = sys.platform.startswith("linux")

type DriveType = Literal["local", "remote", "removable", "unknown"]


#: Named mutex a running editor holds on Windows; the installer's ``AppMutex`` checks it so
#: an update never replaces files under a running editor. Never change it (installers
#: already released look for this name).
APP_MUTEX = "Untitled3000.Running"

_running_marker: object = None


def announce_running() -> None:
    """Mark this process as a running editor (Windows: hold :data:`APP_MUTEX`); no-op
    elsewhere. Safe to call more than once."""
    global _running_marker
    if IS_WINDOWS and _running_marker is None:
        from untitled3000.platform import windows

        try:
            _running_marker = windows.create_mutex(APP_MUTEX)
        except OSError:
            _running_marker = None


def restore_child_environment() -> None:
    """Undo what a PyInstaller build on Linux does to the environment: its bootloader points
    ``LD_LIBRARY_PATH`` at the bundled libraries (saving the original in
    ``LD_LIBRARY_PATH_ORIG``). Our own process keeps them — the dynamic loader read the
    variable at startup — but programs we start (git, language servers, the browser,
    WebKit's helper processes) must get the user's environment, not our libraries.
    No-op elsewhere and when run from source."""
    if not IS_LINUX or not getattr(sys, "frozen", False):
        return
    original = os.environ.pop("LD_LIBRARY_PATH_ORIG", None)
    if original:
        os.environ["LD_LIBRARY_PATH"] = original
    else:
        os.environ.pop("LD_LIBRARY_PATH", None)


# Where user tools live on macOS / Linux (uv tool / pipx, Homebrew, cargo, ~/bin). An app
# started from Finder / the Dock (or a desktop launcher) gets a minimal PATH
# (/usr/bin:/bin:/usr/sbin:/sbin on macOS), not the terminal's — language servers, gh / glab,
# clangd … installed there would not be found.
TOOL_DIRS = (
    "~/.local/bin",
    "/opt/homebrew/bin",
    "/opt/homebrew/sbin",
    "/usr/local/bin",
    "~/.cargo/bin",
    "~/bin",
)


def extend_tool_path(
    dirs: tuple[str, ...] = TOOL_DIRS, env: dict[str, str] | os._Environ[str] | None = None
) -> list[str]:
    """Append the existing :data:`TOOL_DIRS` missing from ``PATH`` (after the user's own
    entries, so their order wins); returns what was added. No-op on Windows."""
    if IS_WINDOWS:
        return []
    env = os.environ if env is None else env
    current = [p for p in env.get("PATH", "").split(os.pathsep) if p]
    known = {os.path.realpath(p) for p in current}
    added: list[str] = []
    for d in dirs:
        full = os.path.expanduser(d)
        if os.path.isdir(full) and os.path.realpath(full) not in known:
            added.append(full)
            known.add(os.path.realpath(full))
    if added:
        env["PATH"] = os.pathsep.join([*current, *added])
    return added


class FolderPickerUnavailable(RuntimeError):
    """No native folder picker here (other OS, COM failure) — use the toolkit's dialog."""


def pick_folder(
    parent_hwnd: int | None,
    title: str = "Open Folder",
    initial: str | os.PathLike[str] | None = None,
) -> Path | None:
    r"""Native "select folder" dialog, modal over ``parent_hwnd``; ``None`` on cancel.

    Windows: the ``IFileOpenDialog`` folder picker (:mod:`untitled3000.platform.winfolder`),
    whose navigation pane includes **Linux** (WSL, ``\\wsl.localhost\<distro>``) — unlike
    ``wx.DirDialog``. Raises :class:`FolderPickerUnavailable` on other OSes or when the dialog
    cannot be created; callers fall back to their toolkit's directory dialog.
    """
    if not IS_WINDOWS:
        raise FolderPickerUnavailable("no native folder picker on this platform")
    from untitled3000.platform import winfolder

    try:
        chosen = winfolder.pick_folder(parent_hwnd, title, initial)
    except OSError as e:
        raise FolderPickerUnavailable(str(e)) from e
    return Path(chosen) if chosen else None


def right_alt_down() -> bool:
    """True while the right Alt key is held — on Windows that means AltGr (reported as Ctrl+Alt)."""
    if IS_WINDOWS:
        from untitled3000.platform import windows

        return windows.right_alt_down()
    return False


def drive_type(path: str) -> DriveType:
    r"""Kind of storage behind ``path`` (on Windows a drive root like ``C:\`` works best).

    Windows: ``GetDriveTypeW`` — fixed disks and RAM disks are ``local``, mapped network drives
    and UNC shares ``remote``, USB sticks / optical drives ``removable``. Linux / macOS: the
    mount table (:mod:`untitled3000.platform.posixfs`) — network file systems (NFS, SMB,
    sshfs, WSL's ``/mnt/c``) are ``remote``, everything else ``local``. Never touches the
    file system behind ``path``; ``unknown`` when the answer cannot be found.
    """
    if not IS_WINDOWS:
        from untitled3000.platform import posixfs

        return posixfs.mount_kind(path) or "unknown"
    from untitled3000.platform import windows

    try:
        t = windows.get_drive_type(path)
    except (OSError, ValueError):
        return "unknown"
    if t in (windows.DRIVE_FIXED, windows.DRIVE_RAMDISK):
        return "local"
    if t == windows.DRIVE_REMOTE:
        return "remote"
    if t in (windows.DRIVE_REMOVABLE, windows.DRIVE_CDROM):
        return "removable"
    return "unknown"


def reveal_command(path: str | os.PathLike[str]) -> list[str] | None:
    """Command line that shows ``path`` selected in the system file manager, or ``None``
    where there is no such command (Linux: callers open the parent folder instead).

    Windows: ``explorer /select,<path>``; macOS: ``open -R <path>`` (Finder).
    """
    p = os.fspath(path)
    if IS_WINDOWS:
        return ["explorer", "/select,", p]
    if IS_MACOS:
        return ["open", "-R", p]
    return None
