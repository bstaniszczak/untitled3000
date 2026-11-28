"""Exceptions of the git service (all derive from :class:`GitException`)."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from untitled3000.services.git.commandlog import display_args

_TAIL = 4000  # characters of stdout kept in an error


class GitException(Exception):
    """Base class: catch this to handle every git service failure."""


class GitNotFound(GitException):
    """The git executable was not found (setting ``git.path`` / PATH)."""

    def __init__(self, searched: str) -> None:
        self.searched = searched
        super().__init__(f"git executable not found ({searched})")


class NotARepository(GitException):
    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        super().__init__(f"not inside a git repository: {path}")


def _decode(data: bytes | str) -> str:
    if isinstance(data, str):
        return data
    return data.decode("utf-8", "replace")


class GitError(GitException):
    """A git command exited with an unexpected status.

    ``stderr`` is the full error output (progress lines removed), ``stdout_tail`` the end of
    the standard output — hooks (pre-commit, commit-msg …) often print their complaints
    there. ``str(err)`` is a readable multi-line message for the UI.
    """

    def __init__(
        self,
        argv: Sequence[str],
        returncode: int,
        stdout: bytes | str = b"",
        stderr: bytes | str = b"",
        *,
        message: str | None = None,
    ) -> None:
        self.argv = tuple(argv)
        self.returncode = returncode
        out = _decode(stdout)
        self.stdout_tail = out[-_TAIL:] if len(out) > _TAIL else out
        self.stderr = _decode(stderr)
        super().__init__(message or self._format())

    @property
    def command(self) -> str:
        """The failed command as the user would type it (``git commit -F -``)."""
        return " ".join(display_args(self.argv))

    @property
    def summary(self) -> str:
        """First meaningful error line, without git's ``fatal:`` / ``error:`` prefix."""
        for line in (self.stderr or self.stdout_tail).splitlines():
            line = line.strip()
            if not line or line.startswith(("hint:", "warning:")):
                continue
            for prefix in ("fatal: ", "error: "):
                if line.startswith(prefix):
                    return line[len(prefix) :]
            return line
        return f"exit code {self.returncode}"

    def _format(self) -> str:
        sub = display_args(self.argv)[1:2]
        head = f"git {sub[0] if sub else ''} failed (exit code {self.returncode})".replace(
            "  ", " "
        )
        parts = [head]
        if self.stderr.strip():
            parts.append(self.stderr.strip())
        if self.stdout_tail.strip():
            parts.append(self.stdout_tail.strip())
        return "\n".join(parts)


class GitTimeout(GitError):
    """The command did not finish in time; its process tree was killed."""

    def __init__(self, argv: Sequence[str], timeout: float, stderr: bytes | str = b"") -> None:
        self.timeout = timeout
        super().__init__(
            argv,
            -1,
            b"",
            stderr,
            message=f"{' '.join(display_args(argv))}: timed out after {timeout:g} s",
        )
