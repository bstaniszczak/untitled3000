"""Parse MicroPython tracebacks from board output and map their frames to local files.

MicroPython prints (most recent call last, innermost frame last)::

    Traceback (most recent call last):
      File "main.py", line 12, in <module>
      File "/lib/sensor.py", line 4, in read
    OSError: [Errno 19] ENODEV

Variants handled: ``\\r\\n`` line ends, frames without ``, in name`` (``SyntaxError``), an
exception line without a message (``KeyboardInterrupt: `` / ``ValueError``), text before and
after the traceback (REPL output), several tracebacks in one text. A traceback is complete
when its exception line has arrived — :func:`parse_tracebacks` ignores an unfinished one at
the end of the text (streamed output) unless ``partial=True``.

Pure; see :class:`~untitled3000.core.mpy_paths.DevicePathMapper` for the path mapping.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from pathlib import Path

from untitled3000.core.mpy_paths import DevicePathMapper

HEADER = "Traceback (most recent call last):"
FRAME_RE = re.compile(r'^\s*File "(?P<file>[^"]*)", line (?P<line>\d+)(?:, in (?P<func>.+?))?\s*$')
_EXC_RE = re.compile(r"^(?P<type>[A-Za-z_][\w.]*)(?::\s?(?P<msg>.*))?$")


@dataclass(frozen=True, slots=True)
class TracebackFrame:
    file: str  # as printed by the board: "main.py", "/lib/x.py", "<stdin>"
    line: int  # 1-based
    function: str | None = None  # None when the board did not print ", in …"
    local_path: Path | None = None  # filled by map_traceback
    text_line: int = 0  # 0-based index of this frame's line in the parsed text


@dataclass(frozen=True, slots=True)
class MpyTraceback:
    frames: tuple[TracebackFrame, ...]
    exc_type: str  # "ValueError"; "" if the exception line did not look like one
    message: str  # text after "Type: " (may be empty)
    first_line: int  # 0-based index of the "Traceback …" line in the parsed text
    last_line: int  # index of the exception line (== last frame line + 1 when complete)
    complete: bool = True

    @property
    def summary(self) -> str:
        """``ValueError: bad value`` (the board's last line)."""
        if not self.exc_type:
            return self.message
        return f"{self.exc_type}: {self.message}" if self.message else self.exc_type

    @property
    def innermost(self) -> TracebackFrame | None:
        return self.frames[-1] if self.frames else None

    @property
    def location(self) -> TracebackFrame | None:
        """Where to jump: the innermost frame that maps to a local file, else the innermost."""
        for f in reversed(self.frames):
            if f.local_path is not None:
                return f
        return self.innermost


def _lines(text: str) -> list[str]:
    return text.replace("\r\n", "\n").replace("\r", "\n").split("\n")


def parse_frame_line(line: str) -> tuple[str, int, str | None] | None:
    """``(file, line, function)`` for one ``  File "x.py", line 3, in f`` line, else None
    (for making single output lines clickable)."""
    m = FRAME_RE.match(line.rstrip("\r\n"))
    if m is None:
        return None
    return m.group("file"), int(m.group("line")), m.group("func")


def parse_tracebacks(text: str, *, partial: bool = False) -> list[MpyTraceback]:
    """All tracebacks in ``text``, in order. Line indexes refer to ``text`` split on any
    line ending."""
    lines = _lines(text)
    out: list[MpyTraceback] = []
    i, n = 0, len(lines)
    while i < n:
        if lines[i].strip() != HEADER:
            i += 1
            continue
        start = i
        frames: list[TracebackFrame] = []
        i += 1
        while i < n:
            m = FRAME_RE.match(lines[i])
            if m is None:
                break
            frames.append(
                TracebackFrame(m.group("file"), int(m.group("line")), m.group("func"), None, i)
            )
            i += 1
        # The exception line: the next line. An empty last element means the text ended
        # with a newline right after the frames (still waiting for the exception line).
        if i >= n or (i == n - 1 and lines[i] == ""):
            if partial:
                out.append(MpyTraceback(tuple(frames), "", "", start, i, complete=False))
            break
        exc = lines[i].strip()
        if exc == HEADER:  # a new traceback started before this one ended
            out.append(MpyTraceback(tuple(frames), "", "", start, i - 1, complete=False))
            continue
        m = _EXC_RE.match(exc)
        if m is not None:
            out.append(
                MpyTraceback(
                    tuple(frames), m.group("type"), (m.group("msg") or "").strip(), start, i
                )
            )
        else:
            out.append(MpyTraceback(tuple(frames), "", exc, start, i))
        i += 1
    return out


def parse_traceback(text: str) -> MpyTraceback | None:
    """The last complete traceback in ``text`` (error output of one run), or None."""
    found = parse_tracebacks(text)
    return found[-1] if found else None


def map_traceback(
    tb: MpyTraceback, mapper: DevicePathMapper, *, must_exist: bool = False
) -> MpyTraceback:
    """``tb`` with ``local_path`` set on every frame that has a local file."""
    frames = tuple(
        replace(f, local_path=mapper.to_local(f.file, must_exist=must_exist)) for f in tb.frames
    )
    return replace(tb, frames=frames)
