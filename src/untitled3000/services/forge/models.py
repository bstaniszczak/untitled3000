"""The shared code review model (GitHub pull requests and GitLab merge requests).

Immutable dataclasses, plain values, safe to hand to the GUI thread. **Line numbers are
1-based** everywhere in this package (like the hosts' APIs and ``core/gitdiff``); the editor
converts to Scintilla's 0-based lines. Timestamps are timezone-aware UTC ``datetime``s (None
when the host did not send one). Paths are repository-relative with ``/``.

Naming: a *change request* is a GitHub pull request or a GitLab merge request; its
``number`` is the PR number / the MR ``iid`` (what users see as ``#12`` / ``!12``).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

from untitled3000.core.gitdiff import FileDiff, Hunk, parse_diff

type ProviderKind = Literal["github", "gitlab"]
type CRState = Literal["open", "closed", "merged"]
type Side = Literal["old", "new"]  # GitHub LEFT / RIGHT; GitLab old_line / new_line
type ReviewState = Literal["approved", "changes_requested", "commented", "dismissed", "pending"]
type ReviewerState = Literal[
    "requested", "approved", "changes_requested", "commented", "dismissed", "pending"
]
type Verdict = Literal["approve", "request_changes", "comment"]
type ChecksState = Literal["success", "failure", "pending", "neutral", "none"]
type CheckStatus = Literal["queued", "in_progress", "completed"]
type CheckConclusion = Literal[
    "success",
    "failure",
    "neutral",
    "cancelled",
    "skipped",
    "timed_out",
    "action_required",
    "stale",
    "manual",
]
type Mergeable = Literal["mergeable", "conflicting", "unknown"]
type FileStatus = Literal["added", "modified", "deleted", "renamed", "copied"]
type ListFilter = Literal["open", "mine", "review_requested", "assigned", "closed", "merged", "all"]
type MergeMethod = Literal["merge", "squash", "rebase"]
type CommentKind = Literal["review", "general"]  # line/file comment vs conversation comment
type LineKind = Literal[" ", "+", "-"]
#: A changed file's "viewed" mark: GitHub's VIEWED / UNVIEWED / DISMISSED (viewed, then
#: changed); GitLab: kept locally with the patch it was marked at.
type ViewedState = Literal["viewed", "unviewed", "changed"]


@dataclass(frozen=True, slots=True)
class AuthStatus:
    tool: str  # "gh" | "glab"
    host: str
    logged_in: bool
    user: str | None = None
    scopes: tuple[str, ...] = ()
    detail: str = ""  # the CLI's message (no token: the CLIs mask it, we never ask for it)


@dataclass(frozen=True, slots=True)
class Suggestion:
    """A suggested change inside a comment (```` ```suggestion ```` block).

    ``text`` replaces the commented lines (GitHub: ``start_line..line``; GitLab:
    ``line - lines_above .. line + lines_below`` from ```` ```suggestion:-2+1 ````). An empty
    ``text`` deletes them. No trailing newline.
    """

    text: str
    lines_above: int = 0
    lines_below: int = 0
    host_id: int | None = None  # GitLab: the suggestion's id (``PUT suggestions/:id/apply``)
    applied: bool = False  # GitLab: already applied (it cannot be applied again)


@dataclass(frozen=True, slots=True)
class Comment:
    id: str  # GitHub: GraphQL node id; GitLab: note id (as a string)
    author: str
    body: str  # Markdown
    created: datetime | None = None
    updated: datetime | None = None
    edited: bool = False
    url: str = ""
    database_id: int | None = None  # GitHub REST id (replies / edit / delete); GitLab note id
    kind: CommentKind = "review"
    pending: bool = False  # part of the viewer's pending review (GitHub) / a draft note (GitLab)
    system: bool = False  # GitLab system note ("added 1 commit")
    viewer_can_edit: bool = False
    viewer_can_delete: bool = False
    suggestions: tuple[Suggestion, ...] = ()

    @property
    def is_suggestion(self) -> bool:
        return bool(self.suggestions)


@dataclass(frozen=True, slots=True)
class DiffPosition:
    """Where a review comment sits in a change request's diff.

    ``side``/``line`` (+ ``start_side``/``start_line`` for a multi-line range) are what
    GitHub needs; ``old_line``/``new_line`` (both for an unchanged line) plus the diff refs
    (``base_sha``, ``start_sha``, ``head_sha``) are what GitLab needs. ``kind`` /
    ``start_kind`` are the diff line kinds (``" "`` context, ``+`` added, ``-`` removed).
    """

    path: str
    side: Side
    line: int
    old_path: str | None = None
    start_line: int | None = None
    start_side: Side | None = None
    old_line: int | None = None
    new_line: int | None = None
    start_old_line: int | None = None
    start_new_line: int | None = None
    kind: LineKind = " "
    start_kind: LineKind = " "
    head_sha: str = ""
    base_sha: str = ""
    start_sha: str = ""
    in_diff: bool = True  # False: an unchanged line outside every hunk (GitLab only)

    @property
    def is_range(self) -> bool:
        return self.start_line is not None and (
            self.start_line != self.line or (self.start_side or self.side) != self.side
        )


@dataclass(frozen=True, slots=True)
class ReviewThread:
    id: str  # GitHub: review thread node id; GitLab: discussion id
    path: str | None  # None: a GitLab discussion that is not attached to a file
    side: Side = "new"
    line: int | None = None  # in the current diff; None when outdated (GitHub)
    start_line: int | None = None  # multi-line comments: first line (None = single line)
    start_side: Side | None = None
    original_line: int | None = None  # line in ``commit`` (where the comment was made)
    original_start_line: int | None = None
    commit: str | None = None  # the commit the original position refers to
    old_path: str | None = None
    resolved: bool = False
    resolvable: bool = True
    outdated: bool = False  # the commented code changed since (GitHub: isOutdated;
    # GitLab: made on an older version of the merge request)
    resolved_by: str | None = None
    comments: tuple[Comment, ...] = ()
    diff_hunk: str = ""  # GitHub: the diff excerpt the comment was made on
    position: DiffPosition | None = None  # GitLab: the full stored position
    viewer_can_resolve: bool = True
    viewer_can_reply: bool = True

    @property
    def is_range(self) -> bool:
        return self.start_line is not None and self.start_line != self.line

    @property
    def first(self) -> Comment | None:
        return self.comments[0] if self.comments else None


@dataclass(frozen=True, slots=True)
class CheckRun:
    name: str
    status: CheckStatus
    conclusion: CheckConclusion | None = None  # None while not completed
    url: str = ""
    workflow: str = ""  # GitHub Actions workflow name; GitLab: the job's stage


@dataclass(frozen=True, slots=True)
class ChecksSummary:
    state: ChecksState = "none"
    runs: tuple[CheckRun, ...] = ()
    url: str = ""  # GitLab: the pipeline page

    @property
    def counts(self) -> dict[str, int]:
        """``{"success": 3, "failure": 1, "pending": 2, …}`` over ``runs``."""
        out: dict[str, int] = {}
        for r in self.runs:
            key = r.conclusion if r.status == "completed" and r.conclusion else "pending"
            out[key] = out.get(key, 0) + 1
        return out


@dataclass(frozen=True, slots=True)
class Review:
    """The latest review verdict of one person."""

    author: str
    state: ReviewState
    submitted: datetime | None = None


@dataclass(frozen=True, slots=True)
class Reviewer:
    login: str  # user login / username, or a team slug (``team=True``)
    state: ReviewerState = "requested"
    team: bool = False


@dataclass(frozen=True, slots=True)
class ChangeRequest:
    provider: ProviderKind
    number: int  # PR number / MR iid
    title: str
    state: CRState
    url: str
    author: str = ""
    body: str = ""
    draft: bool = False
    source_branch: str = ""
    target_branch: str = ""
    head_sha: str = ""
    base_sha: str = ""  # GitHub: base branch tip; GitLab: diff_refs.base_sha (merge base)
    start_sha: str = ""  # GitLab diff_refs.start_sha (target tip); GitHub: = base_sha
    node_id: str = ""  # GitHub: GraphQL node id; GitLab: the MR's global id (numeric string)
    created: datetime | None = None
    updated: datetime | None = None
    labels: tuple[str, ...] = ()
    reviewers: tuple[Reviewer, ...] = ()
    reviews: tuple[Review, ...] = ()
    review_decision: Literal["approved", "changes_requested", "review_required"] | None = None
    approvals_required: int | None = None  # GitLab approval rules
    approvals_left: int | None = None
    mergeable: Mergeable = "unknown"
    merge_status: str = ""  # the host's raw value (mergeStateStatus / detailed_merge_status)
    checks: ChecksSummary = field(default_factory=ChecksSummary)
    comments_count: int = 0  # conversation comments (GitHub issue comments; GitLab notes)
    threads_count: int | None = None  # GitHub review threads (None = unknown)
    additions: int | None = None
    deletions: int | None = None
    changed_files: int | None = None
    cross_repository: bool = False  # from a fork
    maintainer_can_modify: bool = False  # GitHub: a fork's PR accepts the maintainers' commits
    source_repository: str = ""  # "owner/name" / "group/project" of the head (forks)
    source_project_id: int | None = None  # GitLab
    target_project_id: int | None = None  # GitLab
    # What the host says about the *viewer* (None = not known: a list entry, or the host did
    # not tell): may they approve, have they approved, did they write it.
    viewer_can_approve: bool | None = None  # GitLab: user_can_approve; GitHub: not the author
    viewer_has_approved: bool | None = None
    viewer_is_author: bool | None = None

    @property
    def ref(self) -> str:
        """``#12`` (GitHub) / ``!12`` (GitLab)."""
        return f"{'!' if self.provider == 'gitlab' else '#'}{self.number}"

    @property
    def is_open(self) -> bool:
        return self.state == "open"


@dataclass(frozen=True, slots=True)
class ChangedFile:
    path: str
    status: FileStatus
    old_path: str | None = None  # renames / copies: the source path
    additions: int = 0
    deletions: int = 0
    patch: str | None = None  # the unified diff body (hunks only); None: binary / too large
    binary: bool = False

    def diff(self) -> FileDiff | None:
        """The patch parsed with :func:`core.gitdiff.parse_diff` (None without a patch)."""
        if self.patch is None:
            return None
        return parse_patch(self.path, self.old_path, self.patch)

    def hunks(self) -> tuple[Hunk, ...]:
        d = self.diff()
        return d.hunks if d is not None else ()


def parse_patch(path: str, old_path: str | None, patch: str) -> FileDiff | None:
    """A host's per-file patch (starts at the first ``@@``) as a :class:`FileDiff`."""
    old = old_path or path
    head = f"diff --git a/{old} b/{path}\n--- a/{old}\n+++ b/{path}\n"
    body = patch if patch.endswith("\n") else patch + "\n"
    files = parse_diff((head + body).encode("utf-8", "surrogateescape"))
    return files[0] if files else None


@dataclass(frozen=True, slots=True)
class Page[T]:
    items: tuple[T, ...]
    next_cursor: str | None = None  # pass back as ``cursor=`` for the next page
    total: int | None = None


@dataclass(frozen=True, slots=True)
class PendingReview:
    """The viewer's unsubmitted review (GitHub pending review / GitLab draft notes)."""

    id: str  # GitHub: review node id; GitLab: "drafts" (draft notes are per user and MR)
    comments_count: int = 0
    draft_ids: tuple[int, ...] = ()  # GitLab draft note ids


@dataclass(frozen=True, slots=True)
class ThreadLocation:
    """A review thread mapped onto the current text of its file.

    ``line``/``start_line`` are 1-based lines of the *current* text (working tree or the
    buffer passed in); None when the position cannot be found (file deleted, commit not
    available locally). ``exact`` is False when the commented line itself was changed or
    removed since (the location is the nearest line), ``outdated`` repeats the host's flag.
    """

    path: str
    line: int | None
    start_line: int | None = None
    exact: bool = True
    outdated: bool = False
    reason: str = ""  # why there is no / no exact location


@dataclass(frozen=True, slots=True)
class LineEdit:
    """Replace lines ``start..end`` (1-based, inclusive) of ``path`` with ``lines`` — what
    "Apply suggestion" does in the editor (``lines == ()`` deletes them). ``exact`` False:
    the commented code changed since the suggestion was made; the UI should confirm."""

    path: str
    start: int
    end: int
    lines: tuple[str, ...]
    exact: bool = True

    @property
    def text(self) -> str:
        """The replacement as text with ``\\n`` line ends (and a final one, unless empty)."""
        return "".join(f"{ln}\n" for ln in self.lines)


@dataclass(frozen=True, slots=True)
class CreateResult:
    change_request: ChangeRequest
    pushed: bool = False  # the branch was pushed first (``push=True``)
    warnings: tuple[str, ...] = ()  # e.g. a reviewer that could not be requested
