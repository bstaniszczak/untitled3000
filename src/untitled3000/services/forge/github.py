"""GitHub pull requests through ``gh`` (``gh api graphql`` / ``gh api`` REST, ``gh pr
checkout`` — for repositories inside WSL the checkout is plain git through the git service,
:meth:`GitHubRepo.checkout_with_git`).

Reads use GraphQL (one request gives a pull request with reviews, review requests and the
checks of its head commit; review threads with resolution state and node ids), except the
changed files and conversation comments (REST: the files endpoint has the patches). Writes:
REST for single comments, replies, edits, creating pull requests, merging; GraphQL for
pending reviews (``addPullRequestReview`` → ``addPullRequestReviewThread`` …
``submitPullRequestReview``), resolve / unresolve and draft ↔ ready.

Every GraphQL document is a named operation (``query ForgePullRequest …``): the fake
``gh`` of the tests routes on that name.
"""

from __future__ import annotations

import base64
from collections.abc import Mapping
from dataclasses import replace
from datetime import datetime
from typing import Any, cast
from urllib.parse import quote

from untitled3000.core.paths import is_wsl_path
from untitled3000.services.forge.errors import ForgeException, ForgeNotFound, ForgeUnsupported
from untitled3000.services.forge.models import (
    ChangedFile,
    ChangeRequest,
    CheckConclusion,
    CheckRun,
    ChecksState,
    ChecksSummary,
    CheckStatus,
    Comment,
    CreateResult,
    CRState,
    DiffPosition,
    FileStatus,
    ListFilter,
    Mergeable,
    MergeMethod,
    Page,
    PendingReview,
    Review,
    Reviewer,
    ReviewerState,
    ReviewState,
    ReviewThread,
    Side,
    Verdict,
    ViewedState,
)
from untitled3000.services.forge.provider import ForgeRepo, decode_file_payload
from untitled3000.services.forge.runner import NETWORK_TIMEOUT
from untitled3000.services.forge.suggestions import apply_to_text, parse_suggestions

# ----------------------------------------------------------------------------- GraphQL

PR_CORE = """
fragment ForgePRCore on PullRequest {
  id number title body state isDraft url createdAt updatedAt
  author { login } viewerDidAuthor viewerLatestReview { state }
  headRefName baseRefName headRefOid baseRefOid isCrossRepository maintainerCanModify
  headRepository { nameWithOwner }
  additions deletions changedFiles mergeable mergeStateStatus reviewDecision
  labels(first: 30) { nodes { name } }
  comments { totalCount }
  reviewThreads { totalCount }
  commits(last: 1) { nodes { commit { oid statusCheckRollup { state } } } }
}
"""

PR_FULL = (
    PR_CORE
    + """
fragment ForgePRFull on PullRequest {
  ...ForgePRCore
  reviewRequests(first: 30) { nodes { requestedReviewer { __typename
    ... on User { login } ... on Bot { login } ... on Mannequin { login }
    ... on Team { slug } } } }
  latestReviews(first: 50) { nodes { author { login } state submittedAt } }
  commits(last: 1) { nodes { commit { oid statusCheckRollup { state
    contexts(first: 100) { nodes { __typename
      ... on CheckRun { name status conclusion detailsUrl
                        checkSuite { workflowRun { workflow { name } } } }
      ... on StatusContext { context state targetUrl } } } } } } }
}
"""
)

Q_VIEWER = "query ForgeViewer { viewer { login } }"

Q_REPOSITORY = """
query ForgeRepository($owner: String!, $name: String!) {
  repository(owner: $owner, name: $name) { defaultBranchRef { name } }
}
"""

Q_LIST = (
    PR_CORE
    + """
query ForgePullRequests($owner: String!, $name: String!, $states: [PullRequestState!],
                        $first: Int!, $after: String) {
  repository(owner: $owner, name: $name) {
    pullRequests(states: $states, first: $first, after: $after,
                 orderBy: {field: UPDATED_AT, direction: DESC}) {
      totalCount pageInfo { hasNextPage endCursor } nodes { ...ForgePRCore }
    }
  }
}
"""
)

Q_SEARCH = (
    PR_CORE
    + """
query ForgeSearchPullRequests($query: String!, $first: Int!, $after: String) {
  search(query: $query, type: ISSUE, first: $first, after: $after) {
    issueCount pageInfo { hasNextPage endCursor }
    nodes { ... on PullRequest { ...ForgePRCore } }
  }
}
"""
)

Q_VIEW = (
    PR_FULL
    + """
query ForgePullRequest($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) { pullRequest(number: $number) { ...ForgePRFull } }
}
"""
)

Q_BRANCH = (
    PR_CORE
    + """
query ForgeBranchPullRequests($owner: String!, $name: String!, $branch: String!) {
  repository(owner: $owner, name: $name) {
    pullRequests(headRefName: $branch, first: 20,
                 states: [OPEN, CLOSED, MERGED],
                 orderBy: {field: UPDATED_AT, direction: DESC}) {
      nodes { ...ForgePRCore headRepositoryOwner { login } }
    }
  }
}
"""
)

COMMENT_FIELDS = """
fragment ForgeReviewComment on PullRequestReviewComment {
  id databaseId author { login } body createdAt updatedAt lastEditedAt url state
  viewerCanUpdate viewerCanDelete
}
"""

Q_THREADS = (
    COMMENT_FIELDS
    + """
query ForgeReviewThreads($owner: String!, $name: String!, $number: Int!, $after: String) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      reviewThreads(first: 50, after: $after) {
        pageInfo { hasNextPage endCursor }
        nodes {
          id isResolved isOutdated path line startLine originalLine originalStartLine
          diffSide startDiffSide subjectType
          resolvedBy { login }
          viewerCanResolve viewerCanUnresolve viewerCanReply
          comments(first: 100) {
            nodes { ...ForgeReviewComment diffHunk originalCommit { oid } commit { oid } }
          }
        }
      }
    }
  }
}
"""
)

Q_PENDING = """
query ForgePendingReview($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      reviews(states: [PENDING], first: 10) {
        nodes { id viewerDidAuthor comments { totalCount } }
      }
    }
  }
}
"""

M_ADD_REVIEW = """
mutation ForgeAddReview($pr: ID!, $commit: GitObjectID) {
  addPullRequestReview(input: {pullRequestId: $pr, commitOID: $commit}) {
    pullRequestReview { id }
  }
}
"""

M_ADD_THREAD = (
    COMMENT_FIELDS
    + """
mutation ForgeAddReviewThread($input: AddPullRequestReviewThreadInput!) {
  addPullRequestReviewThread(input: $input) {
    thread { id comments(first: 1) { nodes { ...ForgeReviewComment } } }
  }
}
"""
)

M_REPLY = (
    COMMENT_FIELDS
    + """
mutation ForgeAddThreadReply($thread: ID!, $review: ID, $body: String!) {
  addPullRequestReviewThreadReply(input: {pullRequestReviewThreadId: $thread,
                                          pullRequestReviewId: $review, body: $body}) {
    comment { ...ForgeReviewComment }
  }
}
"""
)

M_SUBMIT = """
mutation ForgeSubmitReview($id: ID!, $event: PullRequestReviewEvent!, $body: String) {
  submitPullRequestReview(input: {pullRequestReviewId: $id, event: $event, body: $body}) {
    pullRequestReview { id state }
  }
}
"""

M_DELETE_REVIEW = """
mutation ForgeDeleteReview($id: ID!) {
  deletePullRequestReview(input: {pullRequestReviewId: $id}) { pullRequestReview { id } }
}
"""

M_RESOLVE = """
mutation ForgeResolveThread($id: ID!) {
  resolveReviewThread(input: {threadId: $id}) { thread { id isResolved } }
}
"""

M_UNRESOLVE = """
mutation ForgeUnresolveThread($id: ID!) {
  unresolveReviewThread(input: {threadId: $id}) { thread { id isResolved } }
}
"""

M_READY = (
    PR_FULL
    + """
mutation ForgeMarkReady($id: ID!) {
  markPullRequestReadyForReview(input: {pullRequestId: $id}) {
    pullRequest { ...ForgePRFull }
  }
}
"""
)

M_TO_DRAFT = (
    PR_FULL
    + """
mutation ForgeConvertToDraft($id: ID!) {
  convertPullRequestToDraft(input: {pullRequestId: $id}) { pullRequest { ...ForgePRFull } }
}
"""
)

Q_VIEWED = """
query ForgeViewedFiles($owner: String!, $name: String!, $number: Int!, $after: String) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      files(first: 100, after: $after) {
        pageInfo { hasNextPage endCursor }
        nodes { path viewerViewedState }
      }
    }
  }
}
"""

M_MARK_VIEWED = """
mutation ForgeMarkFileViewed($pr: ID!, $path: String!) {
  markFileAsViewed(input: {pullRequestId: $pr, path: $path}) { pullRequest { id } }
}
"""

M_UNMARK_VIEWED = """
mutation ForgeUnmarkFileViewed($pr: ID!, $path: String!) {
  unmarkFileAsViewed(input: {pullRequestId: $pr, path: $path}) { pullRequest { id } }
}
"""

_VIEWED: dict[str, ViewedState] = {
    "VIEWED": "viewed",
    "UNVIEWED": "unviewed",
    "DISMISSED": "changed",
}

_VERDICT_EVENT: dict[str, str] = {
    "approve": "APPROVE",
    "request_changes": "REQUEST_CHANGES",
    "comment": "COMMENT",
}

# ----------------------------------------------------------------------------- parsing


def _dt(v: Any) -> datetime | None:
    if not isinstance(v, str) or not v:
        return None
    try:
        return datetime.fromisoformat(v.replace("Z", "+00:00"))
    except ValueError:
        return None


def _login(v: Any) -> str:
    if isinstance(v, dict):
        login = cast(dict[str, Any], v).get("login")
        if isinstance(login, str):
            return login
    return "ghost"  # deleted accounts come back as null


def _nodes(v: Any) -> list[dict[str, Any]]:
    if isinstance(v, dict):
        nodes = cast(dict[str, Any], v).get("nodes")
        if isinstance(nodes, list):
            return [n for n in cast(list[Any], nodes) if isinstance(n, dict)]
    return []


def _int(v: Any) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def _str(v: Any) -> str:
    return v if isinstance(v, str) else ""


def _total(v: Any) -> int | None:
    """``{"totalCount": n}`` -> n."""
    return _int(cast(dict[str, Any], v).get("totalCount")) if isinstance(v, dict) else None


_STATE: dict[str, CRState] = {"OPEN": "open", "CLOSED": "closed", "MERGED": "merged"}
_MERGEABLE: dict[str, Mergeable] = {
    "MERGEABLE": "mergeable",
    "CONFLICTING": "conflicting",
    "UNKNOWN": "unknown",
}
_ROLLUP: dict[str, ChecksState] = {
    "SUCCESS": "success",
    "FAILURE": "failure",
    "ERROR": "failure",
    "PENDING": "pending",
    "EXPECTED": "pending",
}
_REVIEW_STATE: dict[str, ReviewState] = {
    "APPROVED": "approved",
    "CHANGES_REQUESTED": "changes_requested",
    "COMMENTED": "commented",
    "DISMISSED": "dismissed",
    "PENDING": "pending",
}
_DECISION = {
    "APPROVED": "approved",
    "CHANGES_REQUESTED": "changes_requested",
    "REVIEW_REQUIRED": "review_required",
}
_CHECK_STATUS: dict[str, CheckStatus] = {
    "QUEUED": "queued",
    "REQUESTED": "queued",
    "WAITING": "queued",
    "PENDING": "queued",
    "IN_PROGRESS": "in_progress",
    "COMPLETED": "completed",
}
_CONCLUSIONS = frozenset(
    {"success", "failure", "neutral", "cancelled", "skipped", "timed_out", "action_required"}
)


def _check_run(node: Mapping[str, Any]) -> CheckRun | None:
    if node.get("__typename") == "StatusContext":
        state = _str(node.get("state")).upper()
        done = state in ("SUCCESS", "FAILURE", "ERROR")
        conclusion: CheckConclusion | None = (
            "success" if state == "SUCCESS" else "failure" if done else None
        )
        return CheckRun(
            _str(node.get("context")),
            "completed" if done else "in_progress",
            conclusion,
            _str(node.get("targetUrl")),
        )
    name = node.get("name")
    if not isinstance(name, str):
        return None
    status = _CHECK_STATUS.get(_str(node.get("status")).upper(), "queued")
    concl_raw = _str(node.get("conclusion")).lower()
    concl = cast(CheckConclusion, concl_raw) if concl_raw in _CONCLUSIONS else None
    if concl_raw == "stale":
        concl = "stale"
    workflow = ""
    suite = node.get("checkSuite")
    if isinstance(suite, dict):
        run = cast(dict[str, Any], suite).get("workflowRun")
        if isinstance(run, dict):
            wf = cast(dict[str, Any], run).get("workflow")
            if isinstance(wf, dict):
                workflow = _str(cast(dict[str, Any], wf).get("name"))
    return CheckRun(name, status, concl, _str(node.get("detailsUrl")), workflow)


def _viewer_approved(mine: Any, latest: Any) -> bool | None:
    """The viewer's latest review is an approval (None: the node did not say anything about
    the viewer)."""
    if isinstance(latest, dict):
        return _str(cast(dict[str, Any], latest).get("state")).upper() == "APPROVED"
    return False if isinstance(mine, bool) else None


def parse_pull_request(node: Mapping[str, Any]) -> ChangeRequest:
    """A ``ForgePRCore`` / ``ForgePRFull`` node → :class:`ChangeRequest`."""
    commits = _nodes(node.get("commits"))
    commit = cast(dict[str, Any], commits[-1].get("commit") or {}) if commits else {}
    rollup = commit.get("statusCheckRollup")
    checks = ChecksSummary()
    if isinstance(rollup, dict):
        rollup_d = cast(dict[str, Any], rollup)
        runs = [r for r in (_check_run(n) for n in _nodes(rollup_d.get("contexts"))) if r]
        checks = ChecksSummary(
            _ROLLUP.get(_str(rollup_d.get("state")).upper(), "none"), tuple(runs)
        )
    reviewers: dict[str, Reviewer] = {}
    for n in _nodes(node.get("reviewRequests")):
        rr = n.get("requestedReviewer")
        if not isinstance(rr, dict):
            continue
        rr_d = cast(dict[str, Any], rr)
        if rr_d.get("__typename") == "Team":
            slug = _str(rr_d.get("slug"))
            if slug:
                reviewers[f"team:{slug}"] = Reviewer(slug, "requested", team=True)
        elif isinstance(rr_d.get("login"), str):
            reviewers[rr_d["login"]] = Reviewer(rr_d["login"], "requested")
    reviews: list[Review] = []
    for n in _nodes(node.get("latestReviews")):
        state = _REVIEW_STATE.get(_str(n.get("state")).upper())
        if state is None:
            continue
        who = _login(n.get("author"))
        reviews.append(Review(who, state, _dt(n.get("submittedAt"))))
        # a re-requested reviewer stays "requested" (reviewRequests lists open requests)
        if state != "pending" and who not in reviewers:
            reviewers[who] = Reviewer(who, cast(ReviewerState, state))
    labels = tuple(_str(n.get("name")) for n in _nodes(node.get("labels")) if n.get("name"))
    comments = node.get("comments")
    threads = node.get("reviewThreads")
    decision = _DECISION.get(_str(node.get("reviewDecision")).upper())
    head_repo = node.get("headRepository")
    base_sha = _str(node.get("baseRefOid"))
    mine = node.get("viewerDidAuthor")
    latest = node.get("viewerLatestReview")
    return ChangeRequest(
        provider="github",
        number=int(node.get("number") or 0),
        title=_str(node.get("title")),
        state=_STATE.get(_str(node.get("state")).upper(), "open"),
        url=_str(node.get("url")),
        author=_login(node.get("author")),
        body=_str(node.get("body")),
        draft=bool(node.get("isDraft")),
        source_branch=_str(node.get("headRefName")),
        target_branch=_str(node.get("baseRefName")),
        head_sha=_str(node.get("headRefOid")) or _str(commit.get("oid")),
        base_sha=base_sha,
        start_sha=base_sha,
        node_id=_str(node.get("id")),
        created=_dt(node.get("createdAt")),
        updated=_dt(node.get("updatedAt")),
        labels=labels,
        reviewers=tuple(reviewers.values()),
        reviews=tuple(reviews),
        review_decision=cast(Any, decision),
        mergeable=_MERGEABLE.get(_str(node.get("mergeable")).upper(), "unknown"),
        merge_status=_str(node.get("mergeStateStatus")),
        checks=checks,
        comments_count=_total(comments) or 0,
        threads_count=_total(threads),
        additions=_int(node.get("additions")),
        deletions=_int(node.get("deletions")),
        changed_files=_int(node.get("changedFiles")),
        cross_repository=bool(node.get("isCrossRepository")),
        maintainer_can_modify=bool(node.get("maintainerCanModify")),
        source_repository=_str(cast(dict[str, Any], head_repo).get("nameWithOwner"))
        if isinstance(head_repo, dict)
        else "",
        # GitHub tells cheaply only that the viewer wrote it (an author cannot approve);
        # whether they have the rights to review is not known in advance
        viewer_is_author=mine if isinstance(mine, bool) else None,
        viewer_can_approve=(not mine) if isinstance(mine, bool) else None,
        viewer_has_approved=_viewer_approved(mine, latest),
    )


def parse_review_comment(n: Mapping[str, Any], *, viewer: str | None = None) -> Comment:
    """A ``ForgeReviewComment`` GraphQL node → :class:`Comment`."""
    body = _str(n.get("body"))
    author = _login(n.get("author"))
    return Comment(
        id=_str(n.get("id")),
        author=author,
        body=body,
        created=_dt(n.get("createdAt")),
        updated=_dt(n.get("updatedAt")),
        edited=bool(n.get("lastEditedAt")),
        url=_str(n.get("url")),
        database_id=_int(n.get("databaseId")),
        kind="review",
        pending=_str(n.get("state")).upper() == "PENDING",
        viewer_can_edit=bool(n.get("viewerCanUpdate", viewer is not None and author == viewer)),
        viewer_can_delete=bool(n.get("viewerCanDelete", viewer is not None and author == viewer)),
        suggestions=parse_suggestions(body),
    )


def parse_rest_comment(
    c: Mapping[str, Any], *, kind: str = "review", viewer: str | None = None
) -> Comment:
    """A REST review comment / issue comment → :class:`Comment`."""
    body = _str(c.get("body"))
    user = c.get("user")
    author = _login(user)
    created, updated = _dt(c.get("created_at")), _dt(c.get("updated_at"))
    mine = viewer is not None and author == viewer
    return Comment(
        id=_str(c.get("node_id")) or str(c.get("id") or ""),
        author=author,
        body=body,
        created=created,
        updated=updated,
        edited=bool(created and updated and updated > created),
        url=_str(c.get("html_url")),
        database_id=_int(c.get("id")),
        kind="general" if kind == "general" else "review",
        viewer_can_edit=mine,
        viewer_can_delete=mine,
        suggestions=parse_suggestions(body) if kind == "review" else (),
    )


def _side(v: Any) -> Side:
    return "old" if _str(v).upper() == "LEFT" else "new"


def parse_thread(n: Mapping[str, Any], *, viewer: str | None = None) -> ReviewThread:
    """A review thread GraphQL node → :class:`ReviewThread`."""
    raw = _nodes(n.get("comments"))
    comments = tuple(parse_review_comment(c, viewer=viewer) for c in raw)
    first = raw[0] if raw else {}
    oc = first.get("originalCommit")
    commit = _str(cast(dict[str, Any], oc).get("oid")) if isinstance(oc, dict) else ""
    line, start = _int(n.get("line")), _int(n.get("startLine"))
    oline, ostart = _int(n.get("originalLine")), _int(n.get("originalStartLine"))
    start_side = _side(n.get("startDiffSide")) if n.get("startDiffSide") else None
    resolved = bool(n.get("isResolved"))
    can_resolve = bool(n.get("viewerCanUnresolve") if resolved else n.get("viewerCanResolve"))
    return ReviewThread(
        id=_str(n.get("id")),
        path=_str(n.get("path")) or None,
        side=_side(n.get("diffSide")),
        line=line,
        start_line=start if start is not None and start != line else None,
        start_side=start_side,
        original_line=oline,
        original_start_line=ostart if ostart is not None and ostart != oline else None,
        commit=commit or None,
        resolved=resolved,
        outdated=bool(n.get("isOutdated")),
        resolved_by=_login(n.get("resolvedBy")) if n.get("resolvedBy") else None,
        comments=comments,
        diff_hunk=_str(first.get("diffHunk")),
        viewer_can_resolve=can_resolve,
        viewer_can_reply=bool(n.get("viewerCanReply", True)),
    )


_FILE_STATUS: dict[str, FileStatus] = {
    "added": "added",
    "removed": "deleted",
    "modified": "modified",
    "renamed": "renamed",
    "copied": "copied",
    "changed": "modified",
    "unchanged": "modified",
}


def parse_rest_file(f: Mapping[str, Any]) -> ChangedFile:
    patch = f.get("patch")
    adds, dels = _int(f.get("additions")) or 0, _int(f.get("deletions")) or 0
    status = _FILE_STATUS.get(_str(f.get("status")), "modified")
    return ChangedFile(
        path=_str(f.get("filename")),
        status=status,
        old_path=_str(f.get("previous_filename")) or None,
        additions=adds,
        deletions=dels,
        patch=patch if isinstance(patch, str) else None,
        binary=not isinstance(patch, str) and adds == 0 and dels == 0 and status != "renamed",
    )


# ----------------------------------------------------------------------------- provider


class GitHubRepo(ForgeRepo):
    kind = "github"
    comments_outside_diff = False
    can_unapprove = False
    can_request_changes = True

    @property
    def _vars(self) -> dict[str, Any]:
        return {"owner": self.ref.owner, "name": self.ref.name}

    @property
    def _rest(self) -> str:
        return f"repos/{self.ref.path}"

    async def _gql(
        self, query: str, variables: Mapping[str, Any] | None = None, *, write: bool = False
    ) -> dict[str, Any]:
        return await self.cli.graphql(query, variables, host=self.ref.host, write=write)

    async def _api(
        self, endpoint: str, *, method: str = "GET", body: Any = None, paginate: bool = False
    ) -> Any:
        return await self.cli.api(
            endpoint, method=method, body=body, host=self.ref.host, paginate=paginate
        )

    # ------------------------------------------------------------------ identity

    async def viewer(self) -> str:
        if self._viewer is None:
            data = await self._gql(Q_VIEWER)
            self._viewer = _login(data.get("viewer"))
        return self._viewer

    async def default_branch(self) -> str:
        data = await self._gql(Q_REPOSITORY, self._vars)
        repo = data.get("repository") or {}
        ref = repo.get("defaultBranchRef") if isinstance(repo, dict) else None
        name = _str(cast(dict[str, Any], ref).get("name")) if isinstance(ref, dict) else ""
        if not name:
            raise ForgeException(f"{self.ref.path} has no default branch (empty repository?)")
        return name

    # ------------------------------------------------------------------ reads

    async def list_change_requests(
        self, filter: ListFilter = "open", *, limit: int | None = None, cursor: str | None = None
    ) -> Page[ChangeRequest]:
        first = max(1, min(limit or self.list_limit, 100))
        if filter in ("mine", "review_requested", "assigned"):
            qual = {
                "mine": "author:@me",
                "review_requested": "review-requested:@me",
                "assigned": "assignee:@me",
            }[filter]
            q = f"repo:{self.ref.path} is:pr is:open {qual} sort:updated-desc"
            data = await self._gql(Q_SEARCH, {"query": q, "first": first, "after": cursor})
            conn = cast(dict[str, Any], data.get("search") or {})
            total = _int(conn.get("issueCount"))
        else:
            states = {
                "open": ["OPEN"],
                "closed": ["CLOSED"],
                "merged": ["MERGED"],
                "all": ["OPEN", "CLOSED", "MERGED"],
            }[filter]
            data = await self._gql(
                Q_LIST, {**self._vars, "states": states, "first": first, "after": cursor}
            )
            repo = cast(dict[str, Any], data.get("repository") or {})
            conn = cast(dict[str, Any], repo.get("pullRequests") or {})
            total = _int(conn.get("totalCount"))
        items = tuple(parse_pull_request(n) for n in _nodes(conn) if n.get("number"))
        info = cast(dict[str, Any], conn.get("pageInfo") or {})
        nxt = _str(info.get("endCursor")) if info.get("hasNextPage") else ""
        return Page(items, nxt or None, total)

    async def get(self, number: int) -> ChangeRequest:
        data = await self._gql(Q_VIEW, {**self._vars, "number": number})
        repo = cast(dict[str, Any], data.get("repository") or {})
        pr = repo.get("pullRequest")
        if not isinstance(pr, dict):
            raise ForgeException(f"pull request #{number} not found in {self.ref.path}")
        return parse_pull_request(cast(dict[str, Any], pr))

    async def find_by_branch(
        self, branch: str, *, source_path: str | None = None
    ) -> ChangeRequest | None:
        data = await self._gql(Q_BRANCH, {**self._vars, "branch": branch})
        repo = cast(dict[str, Any], data.get("repository") or {})
        nodes = _nodes(repo.get("pullRequests"))
        owner = (source_path or self.ref.path).split("/", 1)[0].lower()
        mine = [n for n in nodes if _login(n.get("headRepositoryOwner")).lower() == owner] or (
            [] if source_path else nodes
        )
        if not mine:
            return None
        best = next((n for n in mine if _str(n.get("state")) == "OPEN"), mine[0])
        return parse_pull_request(best)

    async def files(self, cr: ChangeRequest) -> list[ChangedFile]:
        data = await self._api(f"{self._rest}/pulls/{cr.number}/files?per_page=100", paginate=True)
        rows = data if isinstance(data, list) else []
        return [parse_rest_file(cast(dict[str, Any], f)) for f in rows if isinstance(f, dict)]

    async def threads(self, cr: ChangeRequest) -> list[ReviewThread]:
        viewer = self._viewer
        out: list[ReviewThread] = []
        after: str | None = None
        while True:
            data = await self._gql(Q_THREADS, {**self._vars, "number": cr.number, "after": after})
            repo = cast(dict[str, Any], data.get("repository") or {})
            pr = cast(dict[str, Any], repo.get("pullRequest") or {})
            conn = cast(dict[str, Any], pr.get("reviewThreads") or {})
            out += [parse_thread(n, viewer=viewer) for n in _nodes(conn)]
            info = cast(dict[str, Any], conn.get("pageInfo") or {})
            if not info.get("hasNextPage") or not info.get("endCursor"):
                return out
            after = _str(info.get("endCursor"))

    async def comments(self, cr: ChangeRequest) -> list[Comment]:
        data = await self._api(
            f"{self._rest}/issues/{cr.number}/comments?per_page=100", paginate=True
        )
        rows = data if isinstance(data, list) else []
        return [
            parse_rest_comment(cast(dict[str, Any], c), kind="general", viewer=self._viewer)
            for c in rows
            if isinstance(c, dict)
        ]

    # ------------------------------------------------------------------ writes

    async def _create(
        self,
        head_branch: str,
        source_path: str,
        base: str,
        *,
        title: str,
        body: str,
        draft: bool,
        reviewers: tuple[str, ...],
        labels: tuple[str, ...],
        pushed: bool,
    ) -> CreateResult:
        head_owner = source_path.split("/", 1)[0]
        head = head_branch if source_path == self.ref.path else f"{head_owner}:{head_branch}"
        created = await self._api(
            f"{self._rest}/pulls",
            method="POST",
            body={"title": title, "head": head, "base": base, "body": body, "draft": draft},
        )
        number = (
            _int(cast(dict[str, Any], created).get("number")) if isinstance(created, dict) else None
        )
        if number is None:
            raise ForgeException("GitHub did not return the new pull request's number")
        warnings: list[str] = []
        users = [r for r in reviewers if "/" not in r]
        teams = [r.split("/", 1)[1] for r in reviewers if "/" in r]
        if users or teams:
            try:
                await self._api(
                    f"{self._rest}/pulls/{number}/requested_reviewers",
                    method="POST",
                    body={"reviewers": users, "team_reviewers": teams},
                )
            except ForgeException as e:
                warnings.append(f"reviewers not requested: {e}")
        if labels:
            try:
                await self._api(
                    f"{self._rest}/issues/{number}/labels",
                    method="POST",
                    body={"labels": list(labels)},
                )
            except ForgeException as e:
                warnings.append(f"labels not set: {e}")
        return CreateResult(await self.get(number), pushed, tuple(warnings))

    async def set_draft(self, cr: ChangeRequest, draft: bool) -> ChangeRequest:
        if cr.draft == draft:
            return cr
        query = M_TO_DRAFT if draft else M_READY
        data = await self._gql(query, {"id": cr.node_id}, write=True)
        key = "convertPullRequestToDraft" if draft else "markPullRequestReadyForReview"
        payload = cast(dict[str, Any], data.get(key) or {})
        pr = payload.get("pullRequest")
        if isinstance(pr, dict):
            return parse_pull_request(cast(dict[str, Any], pr))
        return await self.get(cr.number)

    async def checkout(self, cr: ChangeRequest) -> str:
        if is_wsl_path(self.git.root):
            # gh would run Git for Windows over \\wsl.localhost: slow, and not the git
            # (config, keys, hooks) of the distribution — use our git service instead
            return await self.checkout_with_git(cr)
        await self.cli.run(
            ["pr", "checkout", str(cr.number), "--repo", self.ref.gh_repo],
            cwd=self.git.root,
            write=True,
            timeout=NETWORK_TIMEOUT,
        )
        info = await self.branch_info()
        return info.name if info else cr.source_branch

    async def checkout_with_git(self, cr: ChangeRequest) -> str:
        """What ``gh pr checkout`` does, with plain git (logged by the git runner).

        Same-repository pull request: fetch its branch into ``<remote>/<branch>`` and switch
        to the local branch tracking it (fast-forwarded when it exists). From a fork: fetch
        ``refs/pull/<n>/head`` into ``<remote>/pr/<n>`` and switch to a local branch named
        like the head branch (``<owner>-<branch>`` when an unrelated branch has that name)
        whose ``branch.<b>.remote`` is the fork's URL and ``branch.<b>.merge`` its branch —
        so pushing goes to the fork and :meth:`current` finds the pull request again.
        """
        remote = self.ref.remote or "origin"
        local = {b.name for b in await self.git.branches(remotes=False)}
        if not cr.cross_repository and cr.source_branch:
            branch = cr.source_branch
            await self.git.git(
                "fetch",
                remote,
                f"+refs/heads/{branch}:refs/remotes/{remote}/{branch}",
                write=True,
                timeout=NETWORK_TIMEOUT,
            )
            if branch in local:
                await self.git.checkout(branch)
                await self.git.git("merge", "--ff-only", f"{remote}/{branch}", write=True)
            else:
                await self.git.git(
                    "switch", "--track", "-c", branch, f"{remote}/{branch}", write=True
                )
            return branch
        ref = f"refs/remotes/{remote}/pr/{cr.number}"
        await self.git.git(
            "fetch",
            remote,
            f"+refs/pull/{cr.number}/head:{ref}",
            write=True,
            timeout=NETWORK_TIMEOUT,
        )
        head = cr.source_branch
        fork_url = self._fork_url(cr.source_repository) if cr.source_repository else ""
        branch = head or f"pr/{cr.number}"
        if head and branch in local and not await self._tracks(branch, fork_url, head):
            owner = cr.source_repository.split("/", 1)[0] if cr.source_repository else ""
            branch = f"{owner}-{head}" if owner else f"pr/{cr.number}"
        if branch in local:
            await self.git.checkout(branch)
            await self.git.git("merge", "--ff-only", ref, write=True)
        else:
            await self.git.git("switch", "-c", branch, ref, write=True)
        if head and fork_url:
            await self.git.git("config", f"branch.{branch}.remote", fork_url, write=True)
            await self.git.git("config", f"branch.{branch}.merge", f"refs/heads/{head}", write=True)
        return branch

    def _fork_url(self, path: str) -> str:
        """Clone URL of ``owner/repo`` on this host, in the protocol of our remote."""
        if self.ref.url.startswith(("https://", "http://")) or not self.ref.url:
            return f"https://{self.ref.host}/{path}.git"
        return f"git@{self.ref.host}:{path}.git"

    async def _tracks(self, branch: str, url: str, head: str) -> bool:
        return (
            await self._config(f"branch.{branch}.remote") == url
            and await self._config(f"branch.{branch}.merge") == f"refs/heads/{head}"
        )

    async def merge(
        self, cr: ChangeRequest, method: MergeMethod = "merge", *, delete_branch: bool = False
    ) -> None:
        await self._api(
            f"{self._rest}/pulls/{cr.number}/merge",
            method="PUT",
            body={"merge_method": method, "sha": cr.head_sha},
        )
        if delete_branch and not cr.cross_repository and cr.source_branch:
            await self._api(f"{self._rest}/git/refs/heads/{cr.source_branch}", method="DELETE")

    # ------------------------------------------------------------------ comments

    def _thread_input(
        self, cr: ChangeRequest, p: DiffPosition, body: str, review: PendingReview
    ) -> dict[str, Any]:
        inp: dict[str, Any] = {
            "pullRequestReviewId": review.id,
            "path": p.path,
            "body": body,
            "line": p.line,
            "side": "LEFT" if p.side == "old" else "RIGHT",
            "subjectType": "LINE",
        }
        if p.is_range and p.start_line is not None:
            inp["startLine"] = p.start_line
            inp["startSide"] = "LEFT" if (p.start_side or p.side) == "old" else "RIGHT"
        return inp

    async def add_comment(
        self,
        cr: ChangeRequest,
        position: DiffPosition,
        body: str,
        *,
        review: PendingReview | None = None,
    ) -> Comment:
        p = position
        if review is not None:
            data = await self._gql(
                M_ADD_THREAD, {"input": self._thread_input(cr, p, body, review)}, write=True
            )
            payload = cast(dict[str, Any], data.get("addPullRequestReviewThread") or {})
            thread = cast(dict[str, Any], payload.get("thread") or {})
            nodes = _nodes(thread.get("comments"))
            if not nodes:
                raise ForgeException("GitHub did not return the new comment")
            c = parse_review_comment(nodes[0], viewer=self._viewer)
            return replace(c, pending=True)
        req: dict[str, Any] = {
            "body": body,
            "commit_id": p.head_sha or cr.head_sha,
            "path": p.path,
            "line": p.line,
            "side": "LEFT" if p.side == "old" else "RIGHT",
        }
        if p.is_range and p.start_line is not None:
            req["start_line"] = p.start_line
            req["start_side"] = "LEFT" if (p.start_side or p.side) == "old" else "RIGHT"
        data = await self._api(f"{self._rest}/pulls/{cr.number}/comments", method="POST", body=req)
        return parse_rest_comment(cast(dict[str, Any], data or {}), viewer=self._viewer)

    async def reply(
        self,
        cr: ChangeRequest,
        thread: ReviewThread,
        body: str,
        *,
        review: PendingReview | None = None,
    ) -> Comment:
        if review is not None:
            data = await self._gql(
                M_REPLY, {"thread": thread.id, "review": review.id, "body": body}, write=True
            )
            payload = cast(dict[str, Any], data.get("addPullRequestReviewThreadReply") or {})
            c = parse_review_comment(
                cast(dict[str, Any], payload.get("comment") or {}), viewer=self._viewer
            )
            return replace(c, pending=True)
        first = thread.first
        if first is None or first.database_id is None:
            raise ForgeException("the thread has no comment to reply to")
        data = await self._api(
            f"{self._rest}/pulls/{cr.number}/comments/{first.database_id}/replies",
            method="POST",
            body={"body": body},
        )
        return parse_rest_comment(cast(dict[str, Any], data or {}), viewer=self._viewer)

    async def set_resolved(self, cr: ChangeRequest, thread: ReviewThread, resolved: bool) -> None:
        await self._gql(M_RESOLVE if resolved else M_UNRESOLVE, {"id": thread.id}, write=True)

    async def add_general_comment(self, cr: ChangeRequest, body: str) -> Comment:
        data = await self._api(
            f"{self._rest}/issues/{cr.number}/comments", method="POST", body={"body": body}
        )
        return parse_rest_comment(
            cast(dict[str, Any], data or {}), kind="general", viewer=self._viewer
        )

    def _comment_endpoint(self, comment: Comment) -> str:
        if comment.database_id is None:
            raise ForgeException("the comment has no REST id")
        kind = "issues" if comment.kind == "general" else "pulls"
        return f"{self._rest}/{kind}/comments/{comment.database_id}"

    async def edit_comment(self, cr: ChangeRequest, comment: Comment, body: str) -> None:
        await self._api(self._comment_endpoint(comment), method="PATCH", body={"body": body})

    async def delete_comment(self, cr: ChangeRequest, comment: Comment) -> None:
        await self._api(self._comment_endpoint(comment), method="DELETE")

    # ------------------------------------------------------------------ reviews

    async def pending_review(self, cr: ChangeRequest) -> PendingReview | None:
        data = await self._gql(Q_PENDING, {**self._vars, "number": cr.number})
        repo = cast(dict[str, Any], data.get("repository") or {})
        pr = cast(dict[str, Any], repo.get("pullRequest") or {})
        for n in _nodes(pr.get("reviews")):
            if n.get("viewerDidAuthor", True):
                return PendingReview(_str(n.get("id")), _total(n.get("comments")) or 0)
        return None

    async def start_review(self, cr: ChangeRequest) -> PendingReview:
        existing = await self.pending_review(cr)
        if existing is not None:
            return existing
        data = await self._gql(
            M_ADD_REVIEW, {"pr": cr.node_id, "commit": cr.head_sha or None}, write=True
        )
        payload = cast(dict[str, Any], data.get("addPullRequestReview") or {})
        review = cast(dict[str, Any], payload.get("pullRequestReview") or {})
        rid = _str(review.get("id"))
        if not rid:
            raise ForgeException("GitHub did not return the new review")
        return PendingReview(rid, 0)

    async def submit_review(
        self, cr: ChangeRequest, review: PendingReview | None, verdict: Verdict, body: str = ""
    ) -> tuple[str, ...]:
        event = _VERDICT_EVENT[verdict]
        if review is None:
            if verdict != "approve" and not body.strip():
                raise ForgeException("a review without line comments needs a text")
            req: dict[str, Any] = {"event": event, "commit_id": cr.head_sha}
            if body:
                req["body"] = body
            await self._api(f"{self._rest}/pulls/{cr.number}/reviews", method="POST", body=req)
            return ()
        await self._gql(
            M_SUBMIT, {"id": review.id, "event": event, "body": body or None}, write=True
        )
        return ()

    async def discard_review(self, cr: ChangeRequest, review: PendingReview) -> None:
        await self._gql(M_DELETE_REVIEW, {"id": review.id}, write=True)

    async def approve(self, cr: ChangeRequest) -> None:
        pending = await self.pending_review(cr)
        await self.submit_review(cr, pending, "approve")

    async def unapprove(self, cr: ChangeRequest) -> None:
        raise ForgeUnsupported(
            "GitHub has no un-approve; submit a new review requesting changes instead"
        )

    # ------------------------------------------------------------------ the diff view

    def _fetch_refspecs(self, cr: ChangeRequest) -> list[str]:
        specs = [f"refs/pull/{cr.number}/head"]
        if cr.target_branch:
            specs.append(f"refs/heads/{cr.target_branch}")
        return specs

    async def viewed_files(self, cr: ChangeRequest) -> dict[str, ViewedState]:
        """``PullRequest.files { path viewerViewedState }`` (all pages)."""
        out: dict[str, ViewedState] = {}
        after: str | None = None
        while True:
            data = await self._gql(Q_VIEWED, {**self._vars, "number": cr.number, "after": after})
            repo = cast(dict[str, Any], data.get("repository") or {})
            pr = cast(dict[str, Any], repo.get("pullRequest") or {})
            conn = cast(dict[str, Any], pr.get("files") or {})
            for n in _nodes(conn):
                path = _str(n.get("path"))
                if path:
                    out[path] = _VIEWED.get(_str(n.get("viewerViewedState")).upper(), "unviewed")
            info = cast(dict[str, Any], conn.get("pageInfo") or {})
            if not info.get("hasNextPage") or not info.get("endCursor"):
                return out
            after = _str(info.get("endCursor"))

    async def set_viewed(self, cr: ChangeRequest, path: str, viewed: bool) -> None:
        """``markFileAsViewed`` / ``unmarkFileAsViewed``."""
        if not cr.node_id:
            raise ForgeException(f"{cr.ref} has no node id (reload it)")
        doc = M_MARK_VIEWED if viewed else M_UNMARK_VIEWED
        await self._gql(doc, {"pr": cr.node_id, "path": path}, write=True)

    def _head_repo(self, cr: ChangeRequest) -> str:
        return cr.source_repository or self.ref.path

    async def file_at_head(self, cr: ChangeRequest, path: str) -> bytes:
        """The contents API at the head commit (on the head repository: a fork's)."""
        if not cr.head_sha:
            raise ForgeException(f"{cr.ref} has no head commit")
        ref = quote(cr.head_sha, safe="")
        endpoint = f"repos/{self._head_repo(cr)}/contents/{quote(path, safe='/')}?ref={ref}"
        try:
            data = await self._api(endpoint)
        except ForgeNotFound as e:
            raise ForgeException(
                f"{path} was not found at the head commit of {cr.ref} (or the source "
                "repository is gone or private)"
            ) from e
        return decode_file_payload(data, path)

    async def commit_suggestion(
        self,
        cr: ChangeRequest,
        thread: ReviewThread,
        comment: Comment,
        index: int,
        message: str,
    ) -> str:
        """There is no "apply suggestion" API: the file at the head commit gets the
        suggestion and is written back with the contents API (``PUT …/contents/{path}``
        with the blob's sha, on the head repository's branch) — GitHub refuses it when the
        file changed on the branch meanwhile. A fork's branch only with "maintainers can
        edit" (or as its owner)."""
        if not cr.is_open:
            raise ForgeException(f"{cr.ref} is {cr.state}")
        edit = self.suggestion_at_head(cr, thread, comment, index)
        head_repo = self._head_repo(cr)
        if cr.cross_repository and not cr.maintainer_can_modify:
            owner = head_repo.split("/", 1)[0].lower()
            if owner != (await self.viewer()).lower():
                raise ForgeException(
                    f"{cr.ref} comes from the fork {head_repo}, which does not allow edits "
                    "by maintainers — ask its author to apply the suggestion"
                )
        if not cr.source_branch:
            raise ForgeException(f"{cr.ref} has no source branch")
        path = quote(edit.path, safe="/")
        data = await self._api(f"repos/{head_repo}/contents/{path}?ref={cr.head_sha}")
        info = cast(dict[str, Any], data) if isinstance(data, dict) else {}
        blob = _str(info.get("sha"))
        raw = info.get("content")
        if not blob or info.get("encoding") != "base64" or not isinstance(raw, str):
            raise ForgeException(f"{edit.path} is too large to change through the API")
        try:
            text = base64.b64decode(raw).decode("utf-8")
        except ValueError as e:  # binascii.Error and UnicodeDecodeError are ValueErrors
            raise ForgeException(f"{edit.path} is not UTF-8 text") from e
        try:
            new_text = apply_to_text(text, edit)
        except ValueError as e:
            raise ForgeException(f"cannot apply the suggestion: {e}") from e
        body = {
            "message": message,
            "content": base64.b64encode(new_text.encode("utf-8")).decode("ascii"),
            "sha": blob,
            "branch": cr.source_branch,
        }
        out = await self._api(f"repos/{head_repo}/contents/{path}", method="PUT", body=body)
        commit = cast(dict[str, Any], out).get("commit") if isinstance(out, dict) else None
        sha = _str(cast(dict[str, Any], commit).get("sha")) if isinstance(commit, dict) else ""
        if not sha:
            raise ForgeException("GitHub did not return the new commit")
        return sha
