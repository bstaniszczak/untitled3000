"""POSIX pseudo-terminal helpers (Linux, macOS): the ``termios`` / ``fcntl`` calls the
terminal service needs. Import only on POSIX."""

from __future__ import annotations

import fcntl
import os
import struct
import termios


def open_pty(cols: int, rows: int) -> tuple[int, int]:
    """``(master, slave)`` file descriptors of a new pseudo-terminal of that size; the
    master is close-on-exec and non-inheritable (only the slave goes to the child)."""
    master, slave = os.openpty()
    os.set_inheritable(master, False)
    set_winsize(slave, cols, rows)
    return master, slave


def set_winsize(fd: int, cols: int, rows: int) -> None:
    """Resize the terminal (the kernel sends ``SIGWINCH`` to its foreground process group)."""
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", max(1, rows), max(1, cols), 0, 0))


def session_members(sid: int) -> list[int]:
    """Processes of session ``sid`` (Linux ``/proc``; empty elsewhere) — a terminal's
    background jobs live in their own process groups but stay in its session."""
    out: list[int] = []
    try:
        entries = os.listdir("/proc")
    except OSError:
        return out
    for name in entries:
        if not name.isdigit():
            continue
        try:
            with open(f"/proc/{name}/stat", "rb") as f:
                stat = f.read()
        except OSError:
            continue
        fields = stat[stat.rfind(b")") + 2 :].split()
        if len(fields) > 3 and fields[3] == str(sid).encode():
            out.append(int(name))
    return out


def make_controlling_tty() -> None:
    """``preexec_fn`` of the child (after ``setsid``): its stdin — the slave — becomes the
    controlling terminal of the new session, so Ctrl+C / Ctrl+Z / job control work."""
    fcntl.ioctl(0, termios.TIOCSCTTY, 0)
