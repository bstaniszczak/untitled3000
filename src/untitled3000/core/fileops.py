"""File operations behind the file tree and tab context menus (no wx).

* :func:`validate_name` — a new file / folder name (Windows rules: invalid characters,
  reserved device names, trailing dot or space, an existing sibling).
* :func:`remap_path` — where a path ends up after renaming a file or folder (open buffers
  under a renamed folder follow it).
* :func:`create_file`, :func:`create_folder`, :func:`rename_path` — refuse to overwrite.
* :func:`count_tree` — how many files / folders a folder holds (delete confirmation).
* :func:`move_to_trash` (Send2Trash → Recycle Bin) / :func:`delete_permanently`.
  Send2Trash on a UNC path (WSL, network shares) does **not** use a Recycle Bin: Windows
  deletes the file permanently and reports success (verified on ``\\\\localhost\\c$``); so
  it does on removable drives (USB sticks, memory cards), which have no Recycle Bin either.
  Callers decide with :func:`has_recycle_bin` and ask before a permanent delete.
* :func:`retrying` — transient Windows sharing violations (a virus scanner or the indexer
  holding a new file for a moment) are retried briefly before an error is reported.
* :func:`describe_error` — readable OS errors (permission denied, file in use, name too long).
* :func:`save_prompt` — the text of the batched "save changes?" question.

All functions that touch the disk are blocking: run them off the GUI thread.
"""

from __future__ import annotations

import errno
import logging
import os
import shutil
import time
from collections.abc import Callable, Iterable
from pathlib import Path

from untitled3000 import platform
from untitled3000.core.paths import classify_path, path_key
from untitled3000.platform import DriveType

log = logging.getLogger(__name__)

INVALID_CHARS = '<>:"/\\|?*'
RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
    | {"COM¹", "COM²", "COM³", "LPT¹", "LPT²", "LPT³"}
)
MAX_NAME = 255
RETRY_ATTEMPTS = 8  # transient sharing violations: ~2 s of retries in total
COUNT_LIMIT = 100_000  # count_tree stops here (huge folders: "more than …")
PROMPT_LIST_LIMIT = 15


def validate_name(name: str, existing: Iterable[str] = (), *, current: str | None = None) -> str:
    """Error message for an invalid file / folder name, ``""`` when it is fine.

    ``existing`` are the sibling names (compared case-insensitively, like Windows);
    ``current`` is the item's own name when renaming (a case-only change is allowed).
    """
    if not name or not name.strip():
        return "A name is required"
    if name in (".", ".."):
        return f'"{name}" is not a valid name'
    bad = sorted({c for c in name if c in INVALID_CHARS or ord(c) < 32})
    if bad:
        shown = " ".join(repr(c)[1:-1] if ord(c) < 32 else c for c in bad)
        return f"A name can't contain {shown}"
    if name[-1] in " .":
        return "A name can't end with a dot or a space"
    if name[0] == " ":
        return "A name can't start with a space"
    if len(name) > MAX_NAME:
        return f"The name is too long (more than {MAX_NAME} characters)"
    stem = name.split(".", 1)[0].rstrip(" ").upper()
    if stem in RESERVED_NAMES:
        return f'"{stem}" is a reserved name on Windows'
    folded = name.casefold()
    if current is not None and folded == current.casefold():
        return ""  # unchanged, or only the letter case changes
    if any(e.casefold() == folded for e in existing):
        return f'"{name}" already exists here'
    return ""


def is_inside(path: Path, folder: Path) -> bool:
    """``path`` is ``folder`` or lies below it (case-insensitive on Windows)."""
    p, f = path_key(path), path_key(folder)
    return p == f or p.startswith(f.rstrip("\\/") + os.sep)


def remap_path(path: Path, old: Path, new: Path) -> Path | None:
    """``path`` after ``old`` was renamed to ``new`` (None: not affected)."""
    if not is_inside(path, old):
        return None
    if path_key(path) == path_key(old):
        return new
    rel = Path(os.path.relpath(path, old))
    return new / rel


def stem_length(name: str, is_dir: bool) -> int:
    """How much of ``name`` a rename pre-selects: files without the extension."""
    if is_dir:
        return len(name)
    dot = name.rfind(".")
    return dot if dot > 0 else len(name)


# -- disk operations (blocking) -------------------------------------------------------------------
def create_file(path: Path) -> None:
    """Create an empty file; FileExistsError if anything has that name."""
    with open(path, "xb"):
        pass


def create_folder(path: Path) -> None:
    path.mkdir()


def is_transient(exc: BaseException) -> bool:
    """Windows sharing violations / access denied that usually pass within a moment (a
    virus scanner or the search indexer has just opened a new file, a watch handle is
    closing)."""
    return isinstance(exc, OSError) and getattr(exc, "winerror", None) in (5, 32, 33)


def retrying[T](fn: Callable[[], T], *, attempts: int = RETRY_ATTEMPTS) -> T:
    """``fn()``, retried with a short back-off while it fails with a transient error."""
    delay = 0.05
    for i in range(attempts):
        try:
            return fn()
        except OSError as e:
            if i == attempts - 1 or not is_transient(e):
                raise
            log.debug("retrying after %s (attempt %d)", e, i + 1)
            time.sleep(delay)
            delay = min(delay * 2, 0.5)
    raise AssertionError("unreachable")


def _case_only_rename(a: Path, b: Path) -> bool:
    """True for a case-only rename on a case-insensitive volume (macOS default APFS), where
    the new spelling "exists" as the old file itself. The names must differ in case only:
    two hard links are one file too, and renaming one onto the other does nothing."""
    if str(a).casefold() != str(b).casefold():
        return False
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def rename_path(old: Path, new: Path) -> None:
    """Rename a file or folder; never overwrites (a case-only rename is fine)."""
    if path_key(old) != path_key(new) and os.path.lexists(new) and not _case_only_rename(old, new):
        raise FileExistsError(errno.EEXIST, "already exists", str(new))
    retrying(lambda: os.rename(old, new))  # Windows: refuses to replace an existing target


def count_tree(path: Path, limit: int = COUNT_LIMIT) -> tuple[int, int, bool]:
    """``(files, folders, truncated)`` below ``path`` (not counting itself)."""
    files = dirs = 0
    stack = [path]
    while stack:
        top = stack.pop()
        try:
            with os.scandir(top) as it:
                for e in it:
                    try:
                        is_dir = e.is_dir(follow_symlinks=False)
                    except OSError:
                        is_dir = False
                    if is_dir:
                        dirs += 1
                        stack.append(Path(e.path))
                    else:
                        files += 1
                    if files + dirs >= limit:
                        return files, dirs, True
        except OSError:
            continue
    return files, dirs, False


def has_recycle_bin(
    path: Path, *, drive_type: Callable[[str], DriveType] = platform.drive_type
) -> bool:
    """Whether deleting ``path`` can go to the Recycle Bin / trash (no disk access).

    Windows: only local fixed disks have one. WSL, UNC shares and network drives don't
    (:func:`~untitled3000.core.paths.classify_path`), and neither do removable drives (USB
    sticks, memory cards) or drives of an unknown kind: Windows deletes there permanently
    while reporting success. Linux / macOS: everything but network file systems (the trash
    also works on removable media, in their own ``.Trash`` folder). ``drive_type`` is
    injectable for tests."""
    if classify_path(path, drive_type=drive_type) != "local":
        return False
    root = _drive_root(path)
    if root is not None:
        return drive_type(root) == "local"
    return not _is_windows_namespace(path)


def _drive_root(path: Path) -> str | None:
    r"""``X:\`` for a drive-letter path (also ``\\?\X:\…``), else None."""
    s = os.fspath(path).replace("/", "\\")
    if s[:4] in ("\\\\?\\", "\\\\.\\"):
        s = s[4:]
    if len(s) >= 2 and s[1] == ":" and s[0].isalpha():
        return f"{s[0].upper()}:\\"
    return None


def _is_windows_namespace(path: Path) -> bool:
    r"""``\\?\Volume{…}\…`` and other device paths: no drive letter to ask about."""
    return os.fspath(path).replace("/", "\\")[:2] == "\\\\"


def move_to_trash(path: Path) -> None:
    """Send2Trash (Recycle Bin). Only for :func:`has_recycle_bin` paths."""
    import send2trash

    retrying(lambda: send2trash.send2trash(str(path)))


def delete_permanently(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        retrying(lambda: shutil.rmtree(path))  # a retry continues with what is left
    else:
        retrying(path.unlink)


def describe_error(exc: BaseException) -> str:
    """Short, readable reason for a failed file operation."""
    winerror = getattr(exc, "winerror", None)
    err = getattr(exc, "errno", None)
    if winerror in (32, 33):
        return "it is in use by another program"
    if winerror in (206,) or err == errno.ENAMETOOLONG:
        return "the name or path is too long"
    if isinstance(exc, FileExistsError) or winerror in (80, 183):
        return "an item with that name already exists"
    if isinstance(exc, FileNotFoundError):
        return "it no longer exists"
    if isinstance(exc, PermissionError) or winerror == 5:
        return "permission denied"
    if winerror == 145 or err == errno.ENOTEMPTY:
        return "the folder is not empty"
    if isinstance(exc, TimeoutError):
        return "the location did not respond"
    text = getattr(exc, "strerror", None) or str(exc) or type(exc).__name__
    return str(text)


def tree_summary(files: int, dirs: int, truncated: bool) -> str:
    """``"3 files and 1 folder"`` (delete confirmation)."""
    if not files and not dirs:
        return "nothing (empty)"
    parts = []
    if files:
        parts.append(f"{files} file{'s' if files != 1 else ''}")
    if dirs:
        parts.append(f"{dirs} folder{'s' if dirs != 1 else ''}")
    text = " and ".join(parts)
    return f"more than {text}" if truncated else text


def save_prompt(names: list[str], *, verb: str = "Save changes to") -> str:
    """One question for several modified files (the list is capped)."""
    if len(names) == 1:
        return f"{verb} {names[0]}?"
    shown = "\n".join(f"  • {n}" for n in names[:PROMPT_LIST_LIMIT])
    more = len(names) - PROMPT_LIST_LIMIT
    if more > 0:
        shown += f"\n  … and {more} more"
    return f"{verb} {len(names)} files?\n\n{shown}"
