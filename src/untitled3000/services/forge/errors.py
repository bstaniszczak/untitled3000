"""Exceptions of the forge service (all derive from :class:`ForgeException`).

``str(error)`` is always a readable message for the UI; ``hint`` (where present) tells the
user what to do next (install the CLI, log in, push the branch …). We never install
anything or ask for tokens: the hints point at the user's own ``gh`` / ``glab``.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from typing import Any

_TAIL = 4000  # characters of stdout / stderr kept in an error

TOOL_NAMES = {"gh": "GitHub CLI (gh)", "glab": "GitLab CLI (glab)"}
INSTALL_HINTS = {
    "gh": (
        "Install the GitHub CLI (https://cli.github.com, e.g. `winget install GitHub.cli`), "
        "then run `gh auth login` in a terminal, or set forge.gh_path."
    ),
    "glab": (
        "Install the GitLab CLI (https://gitlab.com/gitlab-org/cli, e.g. "
        "`winget install GLab.GLab`), then run `glab auth login` in a terminal, or set "
        "forge.glab_path."
    ),
}


class ForgeException(Exception):
    """Base class: catch this to handle every forge service failure."""

    hint: str = ""


class ForgeDisabled(ForgeException):
    def __init__(self) -> None:
        super().__init__("code review integration is disabled (forge.enabled = false)")


class NoForgeRemote(ForgeException):
    """No remote of the repository points at a known GitHub / GitLab host."""

    def __init__(self, remotes: Sequence[str] = ()) -> None:
        from untitled3000.services.forge.remotes import redact_url

        self.remotes = tuple(redact_url(r) for r in remotes)  # logged and shown
        self.hint = (
            "Add the host to forge.github_hosts or forge.gitlab_hosts in the settings if it "
            "is a GitHub Enterprise or self-hosted GitLab server."
        )
        shown = ", ".join(self.remotes) if self.remotes else "none"
        super().__init__(f"no GitHub or GitLab remote found (remotes: {shown})")


class ForgeToolNotFound(ForgeException):
    """``gh`` / ``glab`` is not installed (or the configured path is wrong)."""

    def __init__(self, tool: str, searched: str) -> None:
        self.tool = tool
        self.searched = searched
        self.hint = INSTALL_HINTS.get(tool, "")
        super().__init__(f"{TOOL_NAMES.get(tool, tool)} not found ({searched})")


class ForgeNotLoggedIn(ForgeException):
    """The CLI is installed but not logged in to the host."""

    def __init__(self, tool: str, host: str, detail: str = "") -> None:
        self.tool = tool
        self.host = host
        self.detail = detail
        self.hint = f"Run `{tool} auth login --hostname {host}` in a terminal."
        super().__init__(f"{TOOL_NAMES.get(tool, tool)} is not logged in to {host}")


class BranchNotPushed(ForgeException):
    """Creating a change request needs the branch on the remote first."""

    def __init__(self, branch: str, reason: str, ahead: int = 0) -> None:
        self.branch = branch
        self.reason = reason  # "no_upstream" | "ahead"
        self.ahead = ahead
        self.hint = "Push the branch (or create with push=True)."
        if reason == "ahead":
            msg = f"branch {branch!r} has {ahead} commit(s) that are not pushed"
        else:
            msg = f"branch {branch!r} is not pushed (no upstream branch)"
        super().__init__(msg)


class NotInDiff(ForgeException):
    """A comment position that the host does not accept (line outside the diff …)."""

    def __init__(self, path: str, line: int, reason: str) -> None:
        self.path = path
        self.line = line
        self.reason = reason
        super().__init__(f"{path}:{line}: {reason}")


class ForgeUnsupported(ForgeException):
    """The operation does not exist on this provider (e.g. un-approve on GitHub)."""


class ForgeError(ForgeException):
    """A ``gh`` / ``glab`` command failed.

    ``status`` is the HTTP status when the CLI reported one, ``api_message`` the host's own
    message (REST ``message`` / ``errors[].message``, GraphQL ``errors[].message``),
    ``error_type`` a GraphQL error type (``NOT_FOUND``, ``FORBIDDEN`` …) when present.
    ``retry_after`` (seconds) is set from the response headers by
    :meth:`~untitled3000.services.forge.runner.ForgeCli.api_conditional` when the host sent
    ``Retry-After`` / an exhausted ``X-RateLimit-Reset``.
    """

    retry_after: float | None = None

    def __init__(
        self,
        argv: Sequence[str],
        returncode: int,
        stdout: bytes | str = b"",
        stderr: bytes | str = b"",
        *,
        tool: str = "",
        status: int | None = None,
        api_message: str = "",
        error_type: str = "",
        message: str | None = None,
        hint: str = "",
    ) -> None:
        self.argv = tuple(argv)
        self.returncode = returncode
        self.tool = tool
        out = _decode(stdout)
        err = _decode(stderr)
        self.stdout_tail = out[-_TAIL:]
        self.stderr = err[-_TAIL:]
        self.status = status
        self.api_message = api_message
        self.error_type = error_type
        self.hint = hint
        super().__init__(message or self._format())

    @property
    def summary(self) -> str:
        """One line for a status bar."""
        if self.api_message:
            return self.api_message
        for line in self.stderr.splitlines():
            line = line.strip()
            if line:
                return line.removeprefix(f"{self.tool}: ") if self.tool else line
        return f"exit code {self.returncode}"

    def _format(self) -> str:
        what = TOOL_NAMES.get(self.tool, self.tool or "command")
        head = f"{what} failed"
        if self.status:
            head += f" (HTTP {self.status})"
        return f"{head}: {self.summary}"


class ForgeAuthError(ForgeError):
    """401 / bad credentials / token expired / exit code 4 (gh: authentication required)."""


class ForgePermissionError(ForgeError):
    """403 without rate limiting, GraphQL ``FORBIDDEN``: the account may not do this."""


class ForgeNotFound(ForgeError):
    """404 / GraphQL ``NOT_FOUND`` (or a private repository the account cannot see)."""


class ForgeRateLimited(ForgeError):
    """API rate limit exceeded (403 / 429 with a rate-limit message, GraphQL RATE_LIMITED)."""


class ForgeValidationError(ForgeError):
    """422 / GraphQL ``UNPROCESSABLE``: the request was rejected (e.g. line not in the diff,
    a pull request already exists for the branch)."""


class ForgeTimeout(ForgeError):
    """The command did not finish in time; its process tree was killed."""

    def __init__(self, argv: Sequence[str], timeout: float, *, tool: str = "") -> None:
        self.timeout = timeout
        super().__init__(
            argv,
            -1,
            tool=tool,
            message=f"{TOOL_NAMES.get(tool, tool)} timed out after {timeout:g} s",
        )


# ----------------------------------------------------------------------------- mapping

_HTTP_RE = re.compile(r"\(HTTP (\d{3})\)")
_RATE_RE = re.compile(r"rate limit|secondary rate|abuse detection|too many requests", re.I)
_AUTH_RE = re.compile(
    r"bad credentials|401 unauthorized|token .*(expired|revoked|invalid)|"
    r"authentication required|gh auth login|glab auth login|not logged in|"
    r"has not been authenticated|no token|invalid_token|unauthenticated",
    re.I,
)


def _decode(data: bytes | str) -> str:
    if isinstance(data, str):
        return data
    return data.decode("utf-8", "replace")


def parse_json_values(text: str) -> list[Any]:
    """All JSON values in ``text`` (``gh api --paginate`` prints one per page, back to back).
    Raises ValueError when something that is not JSON is left."""
    dec = json.JSONDecoder()
    out: list[Any] = []
    i, n = 0, len(text)
    while True:
        while i < n and text[i] in " \t\r\n":
            i += 1
        if i >= n:
            return out
        value, i = dec.raw_decode(text, i)
        out.append(value)


def _api_message(body: Any) -> tuple[str, str]:
    """(message, graphql error type) from a REST / GraphQL error body."""
    if not isinstance(body, dict):
        return "", ""
    errors = body.get("errors")
    etype = ""
    parts: list[str] = []
    if isinstance(errors, list):
        for e in errors:
            if isinstance(e, dict):
                if not etype and isinstance(e.get("type"), str):
                    etype = e["type"]
                m = e.get("message")
                if isinstance(m, str) and m:
                    parts.append(m)
                elif isinstance(e.get("code"), str) and isinstance(e.get("field"), str):
                    parts.append(f"{e['field']}: {e['code']}")
            elif isinstance(e, str):
                parts.append(e)
    msg = body.get("message")
    if isinstance(msg, dict):  # GitLab: {"message": {"field": ["is invalid"]}}
        for k, v in msg.items():
            vs = v if isinstance(v, list) else [v]
            parts.append(f"{k} {' '.join(str(x) for x in vs)}".strip())
    elif isinstance(msg, list):
        parts.extend(str(x) for x in msg)
    elif isinstance(msg, str) and msg and not parts:
        # REST 422 is "Validation Failed" + errors[]: the specific messages say more
        parts.append(msg)
    err = body.get("error")
    if isinstance(err, str) and err:
        desc = body.get("error_description")
        parts.append(f"{err}: {desc}" if isinstance(desc, str) and desc else err)
    return "; ".join(p for p in parts if p), etype


def map_error(
    tool: str, argv: Sequence[str], returncode: int, stdout: bytes, stderr: bytes
) -> ForgeError:
    """The typed error for a failed CLI call (HTTP status, GraphQL error type, messages)."""
    out = _decode(stdout)
    err = _decode(stderr)
    m = _HTTP_RE.search(err)
    status = int(m.group(1)) if m else None
    body: Any = None
    try:
        values = parse_json_values(out) if out.strip() else []
        body = values[0] if len(values) == 1 else None
    except ValueError:
        body = None
    api_message, etype = _api_message(body)
    if not api_message:
        for line in err.splitlines():
            line = line.strip()
            if line:
                api_message = _HTTP_RE.sub("", line.removeprefix(f"{tool}: ")).strip()
                break
    text = f"{err}\n{api_message}"
    login_hint = f"Run `{tool} auth login` in a terminal."
    kw: dict[str, Any] = {
        "tool": tool,
        "status": status,
        "api_message": api_message,
        "error_type": etype,
    }
    if etype == "RATE_LIMITED" or status == 429 or (status == 403 and _RATE_RE.search(text)):
        return ForgeRateLimited(
            argv, returncode, out, err, hint="Wait a few minutes and try again.", **kw
        )
    if (
        status == 401
        or (tool == "gh" and returncode == 4)
        or (status is None and _AUTH_RE.search(text))
    ):
        return ForgeAuthError(argv, returncode, out, err, hint=login_hint, **kw)
    if etype == "FORBIDDEN" or status == 403:
        return ForgePermissionError(argv, returncode, out, err, **kw)
    if etype == "NOT_FOUND" or status == 404:
        return ForgeNotFound(
            argv,
            returncode,
            out,
            err,
            hint="Check the repository / number; private repositories need an account with access.",
            **kw,
        )
    if etype == "UNPROCESSABLE" or status in (400, 409, 422):
        return ForgeValidationError(argv, returncode, out, err, **kw)
    return ForgeError(argv, returncode, out, err, **kw)
