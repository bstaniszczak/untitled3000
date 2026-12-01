r"""The ``u3k`` shell command: launcher scripts and user-``PATH`` edits.

``u3k .`` / ``u3k file.py`` in a terminal opens those arguments in the editor (like VS
Code's ``code .``). Each call starts an editor process; when an editor is already running,
that process hands the arguments over to it (single instance,
``services/single_instance.py``) and exits — the running window opens them. The launcher
returns to the shell at once and relative paths are resolved against the terminal's folder.

Where the launcher comes from:

* the Windows installer's task *Add the u3k command to PATH*: ``{app}\bin\u3k.cmd``
  (:data:`SETUP_LAUNCHER`, shipped as ``packaging/windows/u3k.cmd``), ``{app}\bin`` on the
  user ``PATH``;
* the command **Application: Install 'u3k' Command in PATH** (portable zip, AppImage,
  macOS, source runs): :func:`install` writes the script into :func:`shell_command_dir`
  and, on Windows, adds that folder to the user ``PATH`` (``HKCU\Environment``).
  On Linux / macOS no shell start-up file is edited: the folder is ``~/.local/bin`` and the
  user is told when it is not on ``PATH``.

Everything here is plain file and string work. The user ``PATH`` of Windows is reached
through a :class:`UserPath` object (``platform.user_path()``; tests pass a fake), so this
module never touches the registry itself. Run :func:`install` / :func:`uninstall` off the
GUI thread.
"""

from __future__ import annotations

import os
import shlex
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from typing import Protocol

COMMAND = "u3k"
#: First comment line of every launcher we write: :func:`uninstall` removes only those, and
#: :func:`install` never replaces a ``u3k`` someone else put there.
MARKER = "u3k launcher written by Untitled 3000"
#: Executable of the Windows build (``AppExe`` in ``packaging/windows/untitled3000.iss``).
WINDOWS_EXE = "untitled3000.exe"


class ShellCommandError(Exception):
    """The launcher could not be written or removed (message for the user)."""


class UserPath(Protocol):
    """The ``PATH`` new terminals get (Windows: the ``Path`` value of ``HKCU\\Environment``)."""

    def read(self) -> str: ...

    def write(self, value: str) -> None:
        """Store ``value`` and tell running programs the environment changed."""
        ...


@dataclass(frozen=True, slots=True)
class LaunchTarget:
    """What the launcher runs: ``program`` followed by ``args``, then the user's arguments."""

    program: str
    args: tuple[str, ...] = ()


def launch_target(
    *,
    frozen: bool,
    executable: str,
    environ: Mapping[str, str],
    windows: bool,
    exists: Callable[[str], bool] = os.path.isfile,
) -> LaunchTarget:
    """The program a launcher should start for this editor.

    Installed build: the executable itself — on Linux the AppImage (``$APPIMAGE``: the
    executable inside the mounted image disappears when it exits). From source: this Python
    with ``-m untitled3000`` (on Windows ``pythonw.exe`` next to it, so no console window
    opens); the launcher then depends on this checkout's environment.
    """
    if frozen:
        appimage = environ.get("APPIMAGE", "") if not windows else ""
        return LaunchTarget(appimage or executable)
    program = executable
    if windows:
        pythonw = str(PureWindowsPath(executable).with_name("pythonw.exe"))
        if exists(pythonw):
            program = pythonw
    return LaunchTarget(program, ("-m", "untitled3000"))


def _batch_quote(arg: str) -> str:
    # inside a batch file "%" starts a variable: a literal one is "%%"
    return '"' + arg.replace("%", "%%") + '"'


def windows_script(target: LaunchTarget, *, program_expr: str | None = None) -> str:
    """``u3k.cmd``: ``start`` returns to the shell at once (a batch file would otherwise wait
    for the editor) and keeps the current folder; ``%*`` passes the arguments as typed.

    ``program_expr`` replaces the quoted program with a batch expression (the installer's
    launcher finds the editor relative to itself: ``%~dp0..\\untitled3000.exe``).
    """
    program = f'"{program_expr}"' if program_expr is not None else _batch_quote(target.program)
    args = "".join(" " + _batch_quote(a) for a in target.args)
    lines = [
        "@echo off",
        f"rem {MARKER}: opens files and folders in the editor (the running one, if any).",
        f'start "" {program}{args} %*',
    ]
    return "\r\n".join(lines) + "\r\n"


#: The launcher the Windows installer puts into ``{app}\bin`` (``packaging/windows/u3k.cmd``).
SETUP_LAUNCHER = windows_script(LaunchTarget(WINDOWS_EXE), program_expr=rf"%~dp0..\{WINDOWS_EXE}")


def posix_script(target: LaunchTarget) -> str:
    """``u3k`` for Linux / macOS: starts the editor detached from the terminal (``nohup``,
    output dropped, in the background) with the arguments as given."""
    command = " ".join(shlex.quote(p) for p in (target.program, *target.args))
    lines = [
        "#!/bin/sh",
        f"# {MARKER}: opens files and folders in the editor (the running one, if any).",
        f'nohup {command} "$@" >/dev/null 2>&1 &',
    ]
    return "\n".join(lines) + "\n"


def script_name(*, windows: bool) -> str:
    return f"{COMMAND}.cmd" if windows else COMMAND


def script_text(target: LaunchTarget, *, windows: bool) -> str:
    return windows_script(target) if windows else posix_script(target)


# == PATH strings ==============================================================================


def _entry_key(entry: str, *, windows: bool, expand: Callable[[str], str]) -> str:
    e = expand(entry.strip().strip('"'))
    if windows:
        e = e.replace("/", "\\")
        e = e.rstrip("\\") or e
        return e.casefold()
    return e.rstrip("/") or e


def path_contains(
    value: str, entry: str, *, windows: bool, expand: Callable[[str], str] = lambda s: s
) -> bool:
    """Whether ``entry`` is in the ``PATH`` string ``value`` (Windows: case-insensitive;
    trailing separators, quotes and — with ``expand`` — variables like ``%USERPROFILE%``
    do not matter)."""
    sep = ";" if windows else ":"
    key = _entry_key(entry, windows=windows, expand=expand)
    return any(
        _entry_key(e, windows=windows, expand=expand) == key for e in value.split(sep) if e.strip()
    )


def path_with(
    value: str, entry: str, *, windows: bool, expand: Callable[[str], str] = lambda s: s
) -> str | None:
    """``value`` with ``entry`` appended; None when it is already there."""
    if path_contains(value, entry, windows=windows, expand=expand):
        return None
    sep = ";" if windows else ":"
    if not value:
        return entry
    return value + entry if value.endswith(sep) else value + sep + entry


def path_without(
    value: str, entry: str, *, windows: bool, expand: Callable[[str], str] = lambda s: s
) -> str | None:
    """``value`` without ``entry`` (every spelling of it); None when it is not there. The
    other entries stay exactly as they were."""
    sep = ";" if windows else ":"
    key = _entry_key(entry, windows=windows, expand=expand)
    parts = value.split(sep)
    kept = [
        p for p in parts if not p.strip() or _entry_key(p, windows=windows, expand=expand) != key
    ]
    if len(kept) == len(parts):
        return None
    return sep.join(kept)


# == install / uninstall =======================================================================


@dataclass(frozen=True, slots=True)
class ShellCommandResult:
    """What :func:`install` / :func:`uninstall` did, with a message for the user."""

    script: Path
    changed: bool
    on_path: bool
    message: str


def _is_ours(script: Path) -> bool:
    try:
        return MARKER in script.read_text(encoding="utf-8", errors="replace")[:500]
    except OSError:
        return False


def install(
    target: LaunchTarget,
    bin_dir: Path,
    *,
    windows: bool,
    user_path: UserPath | None = None,
    inherited_path: str = "",
    setup_bin_dir: Path | None = None,
    expand: Callable[[str], str] = lambda s: s,
) -> ShellCommandResult:
    """Write the ``u3k`` launcher for ``target`` into ``bin_dir``; on Windows add ``bin_dir``
    to ``user_path`` (once). Idempotent.

    ``inherited_path``: the ``PATH`` the editor started with (Linux / macOS: decides the
    "not on PATH" hint). ``setup_bin_dir``: the installer's ``{app}\\bin`` — when it holds
    our launcher and is on the user ``PATH``, nothing is written (Windows).
    """
    name = script_name(windows=windows)
    if windows and setup_bin_dir is not None and user_path is not None:
        setup_script = setup_bin_dir / name
        if _is_ours(setup_script) and path_contains(
            user_path.read(), str(setup_bin_dir), windows=True, expand=expand
        ):
            return ShellCommandResult(
                setup_script,
                False,
                True,
                f"The '{COMMAND}' command is already installed by Setup ({setup_script}). "
                "Change it with Setup's task 'Add the u3k command to PATH'.",
            )
    script = bin_dir / name
    text = script_text(target, windows=windows)
    changed = False
    try:
        if script.exists() and not _is_ours(script):
            raise ShellCommandError(
                f"{script} exists and was not written by Untitled 3000: it was left alone. "
                "Remove or rename it, then run this command again."
            )
        old = script.read_bytes() if script.exists() else None
        new = text.encode("utf-8")
        if old != new:
            bin_dir.mkdir(parents=True, exist_ok=True)
            script.write_bytes(new)
            changed = True
        if not windows and os.name == "posix" and (script.stat().st_mode & 0o111) != 0o111:
            script.chmod(0o755)
            changed = True
    except OSError as e:
        raise ShellCommandError(f"Cannot write {script}: {e.strerror or e}") from e

    if windows:
        if user_path is None:
            raise ShellCommandError("The user PATH cannot be changed on this system.")
        try:
            updated = path_with(user_path.read(), str(bin_dir), windows=True, expand=expand)
            if updated is not None:
                user_path.write(updated)
                changed = True
        except OSError as e:
            raise ShellCommandError(f"Cannot add {bin_dir} to the user PATH: {e}") from e
        how = "Added" if changed else "Already installed:"
        message = (
            f"{how} '{COMMAND}' ({script}); its folder is on your user PATH. "
            f"Open a new terminal and type '{COMMAND} .' or '{COMMAND} file.py'."
        )
        return ShellCommandResult(script, changed, True, message)

    on_path = path_contains(inherited_path, str(bin_dir), windows=False)
    how = "Installed" if changed else "Already installed:"
    message = f"{how} '{COMMAND}' ({script})."
    if on_path:
        message += f" Type '{COMMAND} .' or '{COMMAND} file.py' in a terminal."
    else:
        message += (
            f" {bin_dir} is not on your PATH: add it in your shell's start-up file, e.g. "
            f'export PATH="{bin_dir}:$PATH" in ~/.bashrc or ~/.zshrc, then open a new '
            "terminal."
        )
    return ShellCommandResult(script, changed, on_path, message)


def uninstall(
    bin_dir: Path,
    *,
    windows: bool,
    user_path: UserPath | None = None,
    setup_bin_dir: Path | None = None,
    expand: Callable[[str], str] = lambda s: s,
) -> ShellCommandResult:
    """Remove the launcher :func:`install` wrote (only ours) and, on Windows, ``bin_dir`` from
    the user ``PATH`` (only that entry; the folder too once empty). Idempotent. The
    installer's ``{app}\\bin`` (``setup_bin_dir``) is Setup's to remove: only mentioned."""
    script = bin_dir / script_name(windows=windows)
    changed = False
    notes: list[str] = []
    try:
        if script.exists():
            if _is_ours(script):
                script.unlink()
                changed = True
            else:
                notes.append(f"{script} was not written by Untitled 3000 and was left alone.")
        if windows and bin_dir.is_dir() and not any(bin_dir.iterdir()):
            bin_dir.rmdir()
    except OSError as e:
        raise ShellCommandError(f"Cannot remove {script}: {e.strerror or e}") from e
    if windows and user_path is not None:
        try:
            updated = path_without(user_path.read(), str(bin_dir), windows=True, expand=expand)
            if updated is not None:
                user_path.write(updated)
                changed = True
        except OSError as e:
            raise ShellCommandError(f"Cannot remove {bin_dir} from the user PATH: {e}") from e
    if windows and setup_bin_dir is not None and _is_ours(setup_bin_dir / script.name):
        notes.append(
            f"The '{COMMAND}' command installed by Setup ({setup_bin_dir / script.name}) stays: "
            "run Setup again without the task 'Add the u3k command to PATH' to remove it."
        )
    head = f"Removed the '{COMMAND}' command." if changed else f"No '{COMMAND}' command to remove."
    return ShellCommandResult(script, changed, False, " ".join([head, *notes]))
