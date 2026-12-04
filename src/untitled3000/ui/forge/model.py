"""Pure helpers of the code review UI (no wx, no service import at module level): status
texts, error → readable state, review thread annotations, the details page of a pull /
merge request (HTML for ``wx.html``), comment line ranges, default titles.

Lines are **1-based** here (like the forge model); the editor converts.
"""

from __future__ import annotations

import html
import re
import textwrap
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from untitled3000.core.patch_lines import PatchRange
    from untitled3000.services.forge import (
        ChangedFile,
        ChangeRequest,
        Comment,
        ReviewThread,
        ThreadLocation,
    )
    from untitled3000.services.forge.models import ListFilter

type ForgeStatus = Literal[
    "idle", "opening", "ok", "disabled", "no_remote", "tool_missing", "not_logged_in", "error"
]
type ThreadsMode = Literal["full", "compact", "off"]
# the pane's filters: the service's list filters + "waiting" (the review inbox, no request)
type PaneFilter = ListFilter | Literal["waiting"]

FILTERS: tuple[tuple[PaneFilter, str], ...] = (
    ("open", "Open"),
    ("waiting", "Waiting for my review"),
    ("mine", "Mine"),
    ("review_requested", "Review requested"),
    ("assigned", "Assigned to me"),
    ("closed", "Closed"),
    ("merged", "Merged"),
)
SESSION_FILTER_KEY = "forge_filter"  # Session.misc: the pane's filter, per project


def filter_to_save(saved: PaneFilter, shown: PaneFilter, *, shortcut: bool) -> PaneFilter:
    """The project's saved filter after the pane switched to ``shown``: what the user chose in
    the pane's own control is kept; the one a shortcut sets (the review-requests counter) is
    shown only, so it does not become the filter of the next start."""
    return saved if shortcut else shown


def parse_filter(value: object) -> PaneFilter:
    """The pane filter saved in a session (``Session.misc``); anything unknown -> ``open``."""
    for name, _ in FILTERS:
        if name == value:
            return name
    return "open"


WRAP = 100  # annotation body lines are wrapped at this many characters
MAX_BODY_LINES = 12  # per comment in the editor annotation (the pane shows everything)

# annotation styles, relative to the view's annotation style offset (ui/forge/decor.py);
# never 0: the styles string is passed as a C string
S_HEAD, S_BODY, S_DIM, S_CODE, S_NOTE, S_BAR = 1, 2, 3, 4, 5, 6
ANNOTATION_STYLES = (S_HEAD, S_BODY, S_DIM, S_CODE, S_NOTE, S_BAR)
BAR = "▌ "  # the coloured stripe on the left of every annotation line (S_BAR)


# ----------------------------------------------------------------------------- names


def noun(kind: str | None) -> str:
    return "merge request" if kind == "gitlab" else "pull request"


def pane_title(kind: str | None, waiting: int = 0) -> str:
    """The pane caption; ``waiting`` = review requests waiting for me in this repository."""
    if kind == "github":
        title = "Pull Requests"
    elif kind == "gitlab":
        title = "Merge Requests"
    else:
        return "Code Review"
    return f"{title} ({waiting} to review)" if waiting else title


def provider_name(kind: str | None) -> str:
    return {"github": "GitHub", "gitlab": "GitLab"}.get(kind or "", "")


def filter_label(name: str) -> str:
    return next((label for f, label in FILTERS if f == name), name)


SPINNER_FRAMES = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏")  # first column while loading


class LoadTracker:
    """What the pane is loading, for its spinner (wx-free). Every ``start_*`` returns a
    token; ``finish_*(token)`` clears the state only when that token is still the latest,
    so a stale completion never clears a newer request's spinner."""

    def __init__(self) -> None:
        self._seq = 0
        self.details_number: int | None = None  # the request whose content loads
        self._details_token = 0
        self.list_filter: str | None = None  # the filter whose list loads
        self._list_token = 0

    def _next(self) -> int:
        self._seq += 1
        return self._seq

    def start_details(self, number: int) -> int:
        self.details_number = number
        self._details_token = self._next()
        return self._details_token

    def finish_details(self, token: int) -> bool:
        """True when ``token`` was the latest load (the spinner stops)."""
        if token != self._details_token or self.details_number is None:
            return False
        self.details_number = None
        return True

    def start_list(self, filter: str) -> int:
        self.list_filter = filter
        self._list_token = self._next()
        return self._list_token

    def finish_list(self, token: int) -> bool:
        if token != self._list_token or self.list_filter is None:
            return False
        self.list_filter = None
        return True

    def clear(self) -> None:
        """Everything in flight belongs to something else now (another repository)."""
        self._details_token = self._list_token = self._next()
        self.details_number = self.list_filter = None

    @property
    def busy(self) -> bool:
        return self.details_number is not None or self.list_filter is not None


def spinner_text(frame: int, rest: str) -> str:
    """First-column text of a loading row: the spinner glyph in place of the symbol."""
    return f"{SPINNER_FRAMES[frame % len(SPINNER_FRAMES)]} {rest}"


def list_note(
    kind: str | None,
    filter: str,
    *,
    loading: bool,
    shown: int,
    error: str | None = None,
) -> str:
    """The pane's line above the list: ``Loading…`` (nothing to show yet), ``Updating…``
    (the rows shown are the last answer for this filter), why loading failed, or that the
    filter has nothing; ``""`` when the rows speak for themselves."""
    if error is not None:
        return f"Could not load “{filter_label(filter)}”: {error}"
    if loading:
        return "Updating…" if shown else "Loading…"
    if shown:
        return ""
    if filter == "waiting":
        return f"No {noun(kind)}s of this repository are waiting for your review."
    return f"No {noun(kind)}s match “{filter_label(filter)}”."


def relative_time(when: datetime | None, now: datetime | None = None) -> str:
    if when is None:
        return ""
    now = now or datetime.now(UTC)
    secs = (now - when).total_seconds()
    if secs < 60:
        return "just now"
    if secs < 3600:
        return f"{int(secs // 60)} min ago"
    if secs < 86400:
        return f"{int(secs // 3600)} h ago"
    days = int(secs // 86400)
    if days < 30:
        return f"{days} day{'s' if days != 1 else ''} ago"
    return when.astimezone().strftime("%Y-%m-%d")


# ----------------------------------------------------------------------------- state


@dataclass(frozen=True, slots=True)
class Problem:
    """Why code review is not available for a repository (shown in the pane)."""

    status: ForgeStatus
    message: str
    hint: str = ""


def classify_error(exc: BaseException) -> Problem:
    """An exception of ``ForgeService.open`` / a call → a readable state. Never suggests
    installing anything itself: the hints come from the service (CLI install / login)."""
    from untitled3000.services.forge import (
        ForgeAuthError,
        ForgeDisabled,
        ForgeError,
        ForgeException,
        ForgeNotLoggedIn,
        ForgeToolNotFound,
        NoForgeRemote,
    )

    if isinstance(exc, ForgeDisabled):
        return Problem("disabled", "Code review is turned off (setting forge.enabled).")
    if isinstance(exc, NoForgeRemote):
        return Problem("no_remote", "This repository has no GitHub or GitLab remote.", exc.hint)
    if isinstance(exc, ForgeToolNotFound):
        what = f"{exc.tool} (the {_cli_name(exc.tool)}) was not found."
        return Problem("tool_missing", what, exc.hint)
    if isinstance(exc, ForgeNotLoggedIn):
        return Problem("not_logged_in", f"{exc.tool} is not logged in to {exc.host}.", exc.hint)
    if isinstance(exc, ForgeAuthError):
        return Problem("not_logged_in", exc.summary, exc.hint)
    if isinstance(exc, ForgeError):
        return Problem("error", exc.summary, exc.hint)
    from untitled3000.services.forge.remotes import redact_url

    # a git failure (checkout / fetch) can carry a remote URL with credentials; the entry
    # stays in Problems for the session
    if isinstance(exc, ForgeException):
        return Problem("error", redact_url(str(exc)), exc.hint)
    return Problem("error", redact_url(str(exc)) or type(exc).__name__)


def _cli_name(tool: str) -> str:
    return "GitLab CLI" if tool == "glab" else "GitHub CLI"


def unresolved(threads: Iterable[ReviewThread]) -> int:
    return sum(1 for t in threads if not t.resolved and t.resolvable)


def status_text(cr: ChangeRequest | None, threads: Sequence[ReviewThread], pending: int) -> str:
    """The status bar part of the current branch's change request:
    ``#12 ✓ approved · ✗ checks · 2 threads · review: 1 pending``."""
    if cr is None:
        return ""
    parts = [cr.ref]
    if cr.state != "open":
        parts[0] += f" {cr.state}"
    elif cr.draft:
        parts[0] += " draft"
    decision = {
        "approved": "✓ approved",
        "changes_requested": "✗ changes requested",
        "review_required": "review required",
    }.get(cr.review_decision or "")
    if decision and cr.state == "open":
        parts[0] += f" {decision}"
    checks = {"failure": "✗ checks", "pending": "… checks", "success": "✓ checks"}.get(
        cr.checks.state
    )
    if checks and cr.state == "open":
        parts.append(checks)
    n = unresolved(threads)
    if n:
        parts.append(f"{n} thread{'s' if n != 1 else ''}")
    if pending:
        parts.append(f"review: {pending} pending")
    return " · ".join(parts)


def list_label(cr: ChangeRequest, *, current: bool = False) -> str:
    flags = []
    if cr.draft:
        flags.append("draft")
    if cr.state != "open":
        flags.append(cr.state)
    tail = f"  [{', '.join(flags)}]" if flags else ""
    return f"{'● ' if current else ''}{cr.ref} {cr.title}{tail}"


# ----------------------------------------------------------------------------- comments


def comment_lines(anchor: tuple[int, int], caret: tuple[int, int]) -> tuple[int, int | None]:
    """``(line, start_line)`` (1-based) of a new comment on a selection from 0-based
    ``(line, column)`` positions; a selection ending at column 0 leaves that line out.
    ``start_line`` is None for one line."""
    (a_line, a_col), (c_line, c_col) = anchor, caret
    if (a_line, a_col) > (c_line, c_col):
        (a_line, a_col), (c_line, c_col) = (c_line, c_col), (a_line, a_col)
    end = c_line
    if end > a_line and c_col == 0:
        end -= 1
    return end + 1, (a_line + 1 if a_line != end else None)


def lines_label(line: int, start: int | None) -> str:
    return f"lines {start}-{line}" if start is not None else f"line {line}"


_KIND_WORD = {"-": "removed", "+": "added", " ": "unchanged"}


def patch_range_label(rng: PatchRange) -> str:
    """Where a comment from a diff tab goes, sides included: ``old line 15 (removed)``,
    ``new lines 11-12``, ``old line 3 to new line 3``."""
    a, b = rng.start, rng.end
    if not rng.is_range:
        return f"{b.side} line {b.line} ({_KIND_WORD[b.kind]})"
    if a.side == b.side:
        return f"{b.side} lines {a.line}-{b.line}"
    return f"{a.side} line {a.line} to {b.side} line {b.line}"


def default_title(branch: str | None, subject: str | None) -> str:
    """Title for a new change request: the last commit's subject, else from the branch
    (``feature/frob-widgets`` → ``Frob widgets``)."""
    if subject and subject.strip():
        return subject.strip().splitlines()[0]
    name = (branch or "").rsplit("/", 1)[-1]
    words = re.sub(r"[-_]+", " ", name).strip()
    return words[:1].upper() + words[1:] if words else ""


def split_message(message: str | None) -> tuple[str, str]:
    """A commit message → (subject, body)."""
    if not message:
        return "", ""
    lines = message.strip().splitlines()
    return (lines[0].strip() if lines else ""), "\n".join(lines[1:]).strip()


def parse_names(text: str) -> tuple[str, ...]:
    """``"@bob, carol  dave"`` → ``("bob", "carol", "dave")`` (reviewers / labels)."""
    return tuple(p.strip().lstrip("@") for p in re.split(r"[,;\s]+", text) if p.strip("@ "))


def parse_labels(text: str) -> tuple[str, ...]:
    """Labels may contain spaces: only commas separate them."""
    return tuple(p.strip() for p in text.split(",") if p.strip())


_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})[ \t]*suggestion(?::-\d+\+\d+)?[ \t]*$")


def body_segments(body: str) -> list[tuple[Literal["text", "suggestion"], str]]:
    """A comment body split into text and ```` ```suggestion ```` blocks (an unterminated
    block stays text, like the services' parser)."""
    lines = body.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    out: list[tuple[Literal["text", "suggestion"], str]] = []
    buf: list[str] = []
    i, n = 0, len(lines)
    while i < n:
        m = _FENCE_RE.match(lines[i])
        if m is not None:
            fence = m.group(1)
            close = re.compile(rf"^ {{0,3}}{re.escape(fence[0])}{{{len(fence)},}}[ \t]*$")
            j = i + 1
            while j < n and not close.match(lines[j]):
                j += 1
            if j < n:
                if buf:
                    out.append(("text", "\n".join(buf).strip("\n")))
                    buf = []
                out.append(("suggestion", "\n".join(lines[i + 1 : j])))
                i = j + 1
                continue
        buf.append(lines[i])
        i += 1
    if buf and "\n".join(buf).strip():
        out.append(("text", "\n".join(buf).strip("\n")))
    return [s for s in out if s[0] == "suggestion" or s[1].strip()]


def first_line(body: str, width: int = 70) -> str:
    for kind, text in body_segments(body):
        if kind == "suggestion":
            return "(suggested change)"
        for ln in text.splitlines():
            if ln.strip():
                s = ln.strip()
                return s if len(s) <= width else s[: width - 1] + "…"
    return ""


# ----------------------------------------------------------------------------- annotations

type Line = tuple[str, int]  # (text, style)


def _wrapped(text: str, indent: str, style: int, limit: int) -> list[Line]:
    out: list[Line] = []
    for raw in text.splitlines() or [""]:
        parts = textwrap.wrap(raw, WRAP, replace_whitespace=False, drop_whitespace=True) or [""]
        out.extend((indent + p, style) for p in parts)
    if len(out) > limit:
        more = len(out) - limit
        out = [*out[:limit], (f"{indent}… ({more} more lines in the Code Review pane)", S_NOTE)]
    return out


def _comment_lines(c: Comment, indent: str, style: int, now: datetime | None) -> list[Line]:
    out: list[Line] = []
    for kind, text in body_segments(c.body):
        if kind == "suggestion":
            out.append((f"{indent}Suggested change (Code Review: Apply Suggestion):", S_NOTE))
            body = text.split("\n") if text else ["(delete the lines)"]
            out.extend((f"{indent}│ {ln}", S_CODE) for ln in body)
        else:
            out.extend(_wrapped(text, indent, style, MAX_BODY_LINES))
    return out


def _has_suggestion(c: Comment) -> bool:
    return bool(c.suggestions) or any(k == "suggestion" for k, _ in body_segments(c.body))


def _flags(t: ReviewThread, loc: ThreadLocation | None) -> list[str]:
    flags: list[str] = []
    if t.resolved:
        flags.append(f"resolved{' by ' + t.resolved_by if t.resolved_by else ''}")
    if t.outdated:
        was = t.original_line
        flags.append(f"outdated{f' (made on line {was} of an older version)' if was else ''}")
    elif loc is not None and not loc.exact:
        flags.append("the commented line changed since")
    if any(c.pending for c in t.comments):
        flags.append("pending")
    return flags


def thread_lines(
    t: ReviewThread,
    loc: ThreadLocation | None = None,
    *,
    mode: ThreadsMode = "full",
    now: datetime | None = None,
) -> list[Line]:
    """The annotation lines of one review thread."""
    first = t.first
    if first is None:
        return []
    dim = t.resolved or t.outdated or (loc is not None and not loc.exact)
    head_style = S_DIM if dim else S_HEAD
    mark = "✓" if t.resolved else ("○" if t.outdated else "●")
    flags = _flags(t, loc)
    tail = f"  — {', '.join(flags)}" if flags else ""
    replies = len(t.comments) - 1
    if mode == "compact" or t.resolved:
        more = f" (+{replies} repl{'ies' if replies != 1 else 'y'})" if replies > 0 else ""
        sugg = " · suggestion" if any(_has_suggestion(c) for c in t.comments) else ""
        text = f"{mark} {first.author}: {first_line(first.body)}{more}{sugg}{tail}"
        return [(text, head_style)]
    when = relative_time(first.created, now)
    out: list[Line] = [(f"{mark} {first.author}{' · ' + when if when else ''}{tail}", head_style)]
    body_style = S_DIM if dim else S_BODY
    out.extend(_comment_lines(first, "   ", body_style, now))
    for c in t.comments[1:]:
        when = relative_time(c.created, now)
        pend = " (pending)" if c.pending else ""
        out.append((f"   ↳ {c.author}{' · ' + when if when else ''}{pend}", head_style))
        out.extend(_comment_lines(c, "     ", body_style, now))
    return out


def annotation(blocks: Sequence[Sequence[Line]]) -> tuple[str, str]:
    """Join thread blocks (one per thread on the line) into Scintilla annotation text and
    its styles string (one style byte per UTF-8 byte of the text, newlines included).
    Every line starts with a coloured stripe (:data:`BAR`) and lines are padded to the same
    width, so a thread reads as one tinted block that is clearly not code."""
    lines: list[Line] = []
    for i, block in enumerate(blocks):
        if i:
            lines.append(("", S_BODY))
        lines.extend(block)
    # pad to one width: the style backgrounds then read as one block
    width = max((len(t) for t, _ in lines), default=0) + 2
    lines = [(t.ljust(width), st) for t, st in lines]
    text_parts: list[str] = []
    style_parts: list[str] = []
    bar_styles = chr(S_BAR) * len(BAR.encode("utf-8"))
    for i, (text, style) in enumerate(lines):
        if i:
            text_parts.append("\n")
            style_parts.append(chr(style))
        text_parts.append(BAR + text)
        style_parts.append(bar_styles + chr(style) * len(text.encode("utf-8")))
    return "".join(text_parts), "".join(style_parts)


def thread_label(t: ReviewThread, *, width: int = 60) -> str:
    """One line for a list / menu: ``src/app.py:12 — bob: Please rename… [resolved]``."""
    first = t.first
    where = t.path or "(general)"
    line = t.line if t.line is not None else t.original_line
    if line is not None and t.path:
        where += f":{line}"
    who = f"{first.author}: {first_line(first.body, width)}" if first else ""
    flags = [f for f in ("resolved" if t.resolved else "", "outdated" if t.outdated else "") if f]
    return f"{where} — {who}{'  [' + ', '.join(flags) + ']' if flags else ''}"


# ----------------------------------------------------------------------------- details page


@dataclass(frozen=True, slots=True)
class Colours:
    fg: str = "#d4d4d4"
    bg: str = "#1e1e1e"
    dim: str = "#8b949e"
    link: str = "#58a6ff"
    ok: str = "#3fb950"
    bad: str = "#f85149"
    warn: str = "#d29922"
    box: str = "#2a2d2e"


def _e(s: object) -> str:
    return html.escape(str(s), quote=True)


def _pre(text: str) -> str:
    return "<br>".join(_e(ln) for ln in text.splitlines()) or "&nbsp;"


def _state_colour(state: str, c: Colours) -> str:
    return {
        "success": c.ok,
        "approved": c.ok,
        "failure": c.bad,
        "changes_requested": c.bad,
        "conflicting": c.bad,
        "pending": c.warn,
        "requested": c.warn,
        "review_required": c.warn,
    }.get(state, c.dim)


def _check_state(run: object) -> str:
    status = getattr(run, "status", "")
    conclusion = getattr(run, "conclusion", None)
    if status != "completed" or conclusion is None:
        return "pending"
    return {"success": "success", "failure": "failure", "timed_out": "failure"}.get(
        str(conclusion), "neutral"
    )


_FILE_MARK = {"added": "A", "modified": "M", "deleted": "D", "renamed": "R", "copied": "C"}


def action_href(nonce: str, action: str) -> str:
    """An editor action link (``thread:0:open``…) of a details page: ``u3k:<nonce>:<action>``.
    The pane follows only links with its own page's ``nonce`` — text written by someone else
    (a description) can never name one, even if it got a ``u3k:`` link through."""
    return f"u3k:{nonce}:{action}" if nonce else f"u3k:{action}"


def files_html(
    files: Sequence[ChangedFile] | None,
    threads: Sequence[ReviewThread],
    c: Colours,
    *,
    current: bool,
    nonce: str = "",
) -> list[str]:
    """The "Files changed" section: status, path, +/-, threads per file, open / diff links.
    "open" (the working-tree file, where threads show inline) only when the change request
    is checked out and the file still exists in it."""
    out = ["<hr>"]
    if files is None:
        out.append(f'<p><b>Files changed</b> <font color="{c.dim}">loading…</font></p>')
        return out
    adds = sum(f.additions for f in files)
    dels = sum(f.deletions for f in files)
    out.append(
        f"<p><b>Files changed</b> ({len(files)}) · "
        f'<font color="{c.ok}">+{adds}</font> <font color="{c.bad}">-{dels}</font>'
    )
    if not current and files:
        out.append(
            f'<br><font color="{c.dim}">Check out the branch to see review threads inline '
            "in the files; <i>diff</i> shows them (and takes new comments) without it.</font>"
        )
    out.append("</p>")
    if not files:
        out.append(f'<p><font color="{c.dim}">No changed files.</font></p>')
        return out
    per_file: dict[str, int] = {}
    for t in threads:
        if t.path:
            per_file[t.path] = per_file.get(t.path, 0) + 1
    rows: list[str] = []
    for i, f in enumerate(files):
        colour = {"added": c.ok, "deleted": c.bad}.get(f.status, c.fg)
        name = _e(f.path)
        if f.old_path and f.old_path != f.path:
            name = f"{_e(f.old_path)} → {name}"
        acts = []
        if current and f.status != "deleted":
            acts.append(f'<a href="{action_href(nonce, f"file:{i}:open")}">open</a>')
        acts.append(f'<a href="{action_href(nonce, f"file:{i}:diff")}">diff</a>')
        n = per_file.get(f.path, 0) + (
            per_file.get(f.old_path, 0) if f.old_path and f.old_path != f.path else 0
        )
        extra = f" · 💬 {n}" if n else ""
        stat = "binary" if f.binary else f"+{f.additions} -{f.deletions}"
        rows.append(
            f'<font color="{colour}"><b>{_FILE_MARK.get(f.status, "?")}</b></font> '
            f'<code>{name}</code> <font color="{c.dim}">{stat}{extra}</font> · ' + " · ".join(acts)
        )
    out.append("<p>" + "<br>".join(rows) + "</p>")
    return out


def patch_text(f: ChangedFile) -> str:
    """A change request file's patch as a unified diff (headers + hunks) for a diff tab
    (``services.forge.patch.patch_text``, which the comment rows are mapped from)."""
    from untitled3000.services.forge.patch import patch_text as text

    return text([f])


def details_html(
    cr: ChangeRequest,
    threads: Sequence[ReviewThread],
    comments: Sequence[Comment],
    *,
    body_html: str,
    colours: Colours,
    current: bool = False,
    now: datetime | None = None,
    font: str = "",
    files: Sequence[ChangedFile] | None = None,
    nonce: str = "",
) -> str:
    """The details of a change request for ``wx.html.HtmlWindow``. Editor actions are
    :func:`action_href` links (``u3k:<nonce>:`` +): ``thread:<i>:<action>`` (open / reply /
    resolve), ``comment:<i>:<action>`` (edit / delete), ``file:<i>:<action>`` (open / diff),
    ``general`` (new conversation comment); others open in the browser (http / https /
    mailto only). ``body_html`` must come from ``RenderOptions(untrusted=True)``. ``files``
    None = still loading."""
    c = colours
    kind = noun(cr.provider)
    out: list[str] = [
        f'<html><body bgcolor="{c.bg}" text="{c.fg}" link="{c.link}">',
        f'<font face="{_e(font)}">' if font else "<font>",
    ]
    state = cr.state + (" · draft" if cr.draft else "")
    out.append(f'<p><b><font size="+1">{_e(cr.ref)} {_e(cr.title)}</font></b><br>')
    cur = f' · <font color="{c.ok}">checked out</font>' if current else ""
    out.append(
        f'<font color="{_state_colour(cr.state, c)}">{_e(state)}</font>{cur} · '
        f"{_e(cr.author)} wants to merge <code>{_e(cr.source_branch)}</code> into "
        f"<code>{_e(cr.target_branch)}</code>"
        f"{' (from ' + _e(cr.source_repository) + ')' if cr.cross_repository else ''}"
        f'<br><font color="{c.dim}">updated {_e(relative_time(cr.updated, now))}'
    )
    if cr.additions is not None or cr.changed_files is not None:
        out.append(f" · {cr.changed_files or 0} files · +{cr.additions or 0} -{cr.deletions or 0}")
    out.append(f'</font> · <a href="{_e(cr.url)}">open in browser</a></p>')
    if cr.labels:
        out.append(f"<p>Labels: {_e(', '.join(cr.labels))}</p>")
    # reviews / approvals
    rows: list[str] = []
    decision = cr.review_decision
    if decision:
        label = decision.replace("_", " ")
        rows.append(f'<b><font color="{_state_colour(decision, c)}">{_e(label)}</font></b>')
    if cr.approvals_required is not None:
        left = cr.approvals_left or 0
        rows.append(
            f"approvals: {max(0, (cr.approvals_required or 0) - left)} of {cr.approvals_required}"
        )
    for r in cr.reviewers:
        who = ("team " if r.team else "") + r.login
        st = r.state.replace("_", " ")
        rows.append(f'{_e(who)} — <font color="{_state_colour(r.state, c)}">{_e(st)}</font>')
    if rows:
        out.append("<p><b>Reviews</b><br>" + "<br>".join(rows) + "</p>")
    if cr.mergeable == "conflicting":
        out.append(f'<p><font color="{c.bad}">Merge conflicts with the target branch.</font></p>')
    # checks / pipeline
    if cr.checks.state != "none" or cr.checks.runs:
        what = "Pipeline" if cr.provider == "gitlab" else "Checks"
        head = f'<b>{what}</b> <font color="{_state_colour(cr.checks.state, c)}">'
        head += f"{_e(cr.checks.state)}</font>"
        if cr.checks.url:
            head += f' · <a href="{_e(cr.checks.url)}">open</a>'
        lines = [head]
        for run in cr.checks.runs:
            st = _check_state(run)
            mark = {"success": "✓", "failure": "✗", "pending": "…"}.get(st, "-")
            name = f"{run.workflow} / {run.name}" if run.workflow else run.name
            label = f"{mark} {_e(name)}"
            if run.url:
                label = f'<a href="{_e(run.url)}">{label}</a>'
            lines.append(f'<font color="{_state_colour(st, c)}">{label}</font>')
        out.append("<p>" + "<br>".join(lines) + "</p>")
    # description
    out.append("<hr>")
    out.append(body_html.strip() or f'<p><font color="{c.dim}">No description.</font></p>')
    out.extend(files_html(files, threads, c, current=current, nonce=nonce))
    # review threads
    out.append("<hr>")
    n_open = unresolved(threads)
    out.append(f"<p><b>Review threads</b> ({n_open} unresolved of {len(threads)})</p>")
    if not threads:
        out.append(f'<p><font color="{c.dim}">None yet.</font></p>')
    for i, t in enumerate(threads):
        first = t.first
        if first is None:
            continue
        flags = _flags(t, None)
        colour = c.dim if t.resolved or t.outdated else c.fg
        where = t.path or "(not attached to a file)"
        line = t.line if t.line is not None else t.original_line
        if t.path and line is not None:
            where += f":{line}"
        acts = [f'<a href="{action_href(nonce, f"thread:{i}:open")}">open</a>'] if t.path else []
        if t.viewer_can_reply:
            acts.append(f'<a href="{action_href(nonce, f"thread:{i}:reply")}">reply</a>')
        if t.resolvable and t.viewer_can_resolve:
            label = "unresolve" if t.resolved else "resolve"
            acts.append(f'<a href="{action_href(nonce, f"thread:{i}:resolve")}">{label}</a>')
        out.append(
            f'<p><font color="{colour}"><b>{_e(where)}</b>'
            f"{'  — ' + _e(', '.join(flags)) if flags else ''}</font> · {' · '.join(acts)}<br>"
        )
        for c_ in t.comments:
            when = relative_time(c_.created, now)
            pend = " (pending)" if c_.pending else ""
            out.append(
                f'<font color="{c.dim}">{_e(c_.author)} · {_e(when)}{pend}</font><br>'
                f'<font color="{colour}">{_comment_html(c_, c)}</font><br>'
            )
        out.append("</p>")
    # conversation
    out.append("<hr>")
    out.append(
        f'<p><b>Conversation</b> · <a href="{action_href(nonce, "general")}">'
        f"add a comment to the {_e(kind)}</a></p>"
    )
    if not comments:
        out.append(f'<p><font color="{c.dim}">No comments.</font></p>')
    for i, cm in enumerate(comments):
        if cm.system:
            continue
        acts = []
        if cm.viewer_can_edit:
            acts.append(f'<a href="{action_href(nonce, f"comment:{i}:edit")}">edit</a>')
        if cm.viewer_can_delete:
            acts.append(f'<a href="{action_href(nonce, f"comment:{i}:delete")}">delete</a>')
        when = relative_time(cm.created, now)
        out.append(
            f'<p><font color="{c.dim}">{_e(cm.author)} · {_e(when)}</font>'
            f"{' · ' + ' · '.join(acts) if acts else ''}<br>{_comment_html(cm, c)}</p>"
        )
    out.append("</font></body></html>")
    return "\n".join(out)


def _comment_html(cm: Comment, c: Colours) -> str:
    parts: list[str] = []
    for kind, text in body_segments(cm.body):
        if kind == "suggestion":
            code = _pre(text) if text else "(delete the lines)"
            parts.append(
                f'<table width="100%" cellpadding="4" bgcolor="{c.box}"><tr><td>'
                f'<font color="{c.dim}">Suggested change</font><br><tt>{code}</tt>'
                "</td></tr></table>"
            )
        else:
            parts.append(_pre(text))
    return "<br>".join(parts)


def message_html(message: str, hint: str, colours: Colours) -> str:
    c = colours
    h = f'<p><font color="{c.dim}">{_e(hint)}</font></p>' if hint else ""
    return f'<html><body bgcolor="{c.bg}" text="{c.fg}"><p>{_e(message)}</p>{h}</body></html>'
