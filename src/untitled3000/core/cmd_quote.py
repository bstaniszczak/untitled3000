r"""Quoting arguments for a command line that ``cmd.exe`` parses (pure, any OS).

Two parsers read such a line one after the other: ``cmd.exe`` itself (``&``, ``|``, ``<``,
``>``, ``^``, ``(`` / ``)`` and ``%NAME%`` outside double quotes; a ``"`` toggles quoting)
and then the started program's own argument parser (the Microsoft C runtime rules:
``\"``, backslashes before a quote). A batch file (``.cmd`` / ``.bat``, e.g. an npm shim
such as ``claude.cmd``) hands its arguments on with ``%*`` as the same text, which ``cmd``
parses once more — so every argument must stay inside double quotes for ``cmd``, every
time:

* each argument is wrapped in ``"…"``;
* ``%`` expands even inside quotes, so the quotes are closed around it and it is written
  as ``^%`` (``a%b`` → ``"a"^%"b"``): ``cmd`` never sees a ``%NAME%`` it knows;
* a ``"`` inside the argument becomes ``""``: for ``cmd`` the quoting toggles twice and
  stays on, the C runtime reads ``""`` inside quotes as one literal ``"``;
* backslashes right before a ``"`` (also the closing one) are doubled.

Line breaks and NUL cannot be carried at all (:class:`ValueError`).
"""

from __future__ import annotations

from collections.abc import Sequence

#: What no argument for cmd.exe can contain.
CMD_IMPOSSIBLE = "\r\n\0"


def cmd_segment(seg: str, *, before_quote: bool) -> str:
    """``seg`` inside a cmd.exe double-quoted string: backslashes right before a ``"`` are
    doubled (the program's argument parser would read ``\\"`` as a quote); with
    ``before_quote`` the end of ``seg`` is such a place (a closing quote follows)."""
    if before_quote:
        stripped = seg.rstrip("\\")
        seg = stripped + "\\" * (2 * (len(seg) - len(stripped)))
    return seg


def _quoted(seg: str) -> str:
    """``seg`` (no ``%``) between double quotes, each inner ``"`` as ``""``."""
    out: list[str] = []
    backslashes = 0
    for c in seg:
        if c == "\\":
            backslashes += 1
            continue
        if c == '"':
            out.append("\\" * (2 * backslashes) + '""')
        else:
            out.append("\\" * backslashes + c)
        backslashes = 0
    out.append("\\" * (2 * backslashes))
    return '"' + "".join(out) + '"'


def cmd_arg(value: str) -> str:
    """``value`` as one argument on a cmd.exe command line (see the module docstring);
    ``ValueError`` for a line break or NUL."""
    if any(c in value for c in CMD_IMPOSSIBLE):
        raise ValueError(f"{value!r} cannot be passed through cmd.exe (a line break or NUL)")
    return "^%".join(_quoted(part) for part in value.split("%"))


def cmd_line(argv: Sequence[str]) -> str:
    """``argv`` (program first) as a cmd.exe command line, every element :func:`cmd_arg`."""
    return " ".join(cmd_arg(a) for a in argv)
