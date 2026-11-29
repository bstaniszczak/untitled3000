"""Review requests waiting for me: the "review inbox" (M9; see ``docs/dev/forge.md``).

wx-free and asyncio, like the rest of the forge service; :class:`ReviewInbox` runs on the
AsyncRuntime loop and returns frozen :class:`InboxSnapshot`\\ s (safe for the GUI thread).

**Waiting for me** = the pull / merge request is open, I am a requested reviewer, and I have
no current review / approval of my own; a re-request counts as waiting again.

* **GitHub** — one GraphQL search per host (``gh api graphql``), covering every repository:
  ``is:pr is:open review-requested:@me`` (my teams included, ``forge.review_team_requests``)
  or ``user-review-requested:@me`` (only me). The search finds the candidates; the live
  pull request nodes decide (:func:`github_waiting`): GitHub removes a *personal* request
  when I submit a review and adds it again on a re-request, so a personal request is always
  waiting; a request only through a team is dropped when my latest submitted review
  (approved / changes requested / commented) is at the current head commit. GitHub search
  sends no ``ETag`` (``Cache-Control: no-cache``) and GraphQL is a POST, so there is no
  conditional request: the interval is the only limit (cost 1 point per poll).
* **GitLab** — per host (glab's config, gitlab.com and self-hosted):
  ``GET merge_requests?scope=all&state=opened&reviewer_username=<me>`` plus, per merge
  request, ``…/reviewers`` (my reviewer ``state`` where GitLab has it) and ``…/approvals``
  (``approved_by``) when the state does not settle it (:func:`gitlab_is_waiting`). Every one
  of these GETs is conditional (``If-None-Match`` with the last ``ETag`` → ``304``), and the
  per-merge-request ones run only when its ``updated_at`` / ``sha`` changed (every review,
  approval, re-request and push adds a system note, which updates it) or every
  :data:`GITLAB_REVALIDATE` seconds — an unchanged inbox costs one 304 per poll.

The CLIs are the forge service's own (:class:`~.runner.ForgeCli`): the Windows ``gh`` /
``glab`` and, for distributions of WSL repositories with ``forge.<tool>_wsl_mode = "inside"``,
the one installed there (:meth:`ReviewInbox.set_roots`). Hosts come from each CLI's login
(:meth:`~.runner.ForgeCli.logged_in_hosts`); a CLI that is missing or not logged in is
simply not polled (``InboxSnapshot.hint`` says why, quietly).

Failures back off per host: ``interval * 2**failures`` (at most an hour, at least the host's
``Retry-After``); offline (network errors) is reported as such and backs off the same way.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, cast
from urllib.parse import urlencode

from untitled3000.core.paths import wsl_parts
from untitled3000.services.forge.config import REVIEW_POLL_MIN, ForgeSettings
from untitled3000.services.forge.errors import (
    ForgeAuthError,
    ForgeError,
    ForgeException,
    ForgeNotFound,
    ForgeRateLimited,
    ForgeTimeout,
    ForgeToolNotFound,
)
from untitled3000.services.forge.models import ChangeRequest, ProviderKind
from untitled3000.services.forge.runner import ForgeCli

log = logging.getLogger(__name__)

MAX_BACKOFF = 3600.0  # s, the longest pause after failures (unless the interval is longer)
REDISCOVER = 1800.0  # s, re-read the CLIs' logged-in hosts (only while some host is polled)
GITHUB_PAGE = 50
GITHUB_MAX_PAGES = 4  # 200 pull requests
GITLAB_PER_PAGE = 100  # one page: a waiting one that changes moves to the top anyway
GITLAB_CONCURRENCY = 4  # parallel …/reviewers and …/approvals calls per host
GITLAB_REVALIDATE = 1800.0  # s, ask an unchanged merge request's reviewers / approvals again

Q_INBOX = """
query ForgeReviewInbox($query: String!, $first: Int!, $after: String) {
  viewer { login }
  search(query: $query, type: ISSUE, first: $first, after: $after) {
    issueCount pageInfo { hasNextPage endCursor }
    nodes { ... on PullRequest {
      number title url state isDraft updatedAt author { login } headRefOid
      repository { nameWithOwner }
      reviewRequests(first: 30) { nodes { requestedReviewer { __typename
        ... on User { login } ... on Bot { login } ... on Mannequin { login }
        ... on Team { slug combinedSlug } } } }
      latestReviews(first: 50) { nodes { author { login } state submittedAt commit { oid } } }
    } }
  }
}
"""

# GitHub review states that count as "my current review" (pending = not submitted,
# dismissed = no longer counts)
_GH_DONE = frozenset({"APPROVED", "CHANGES_REQUESTED", "COMMENTED"})
# GitLab reviewer states (merge_requests/:iid/reviewers, GitLab 16+; older ones send none)
GL_WAITING_STATES = frozenset({"unreviewed", "review_started", "unapproved", "requested"})
GL_DONE_STATES = frozenset({"reviewed", "requested_changes"})

_NETWORK_RE = re.compile(
    r"error connecting to|could not resolve|no such host|dial tcp|connection refused|"
    r"network is unreachable|connection reset|tls handshake|i/o timeout|"
    r"temporary failure in name resolution|getaddrinfo|context deadline exceeded",
    re.I,
)


# ----------------------------------------------------------------------------- model


@dataclass(frozen=True, slots=True)
class WaitingReview:
    """One pull / merge request waiting for my review."""

    provider: ProviderKind
    host: str
    repo: str  # "owner/name" / "group/sub/project"
    number: int  # PR number / MR iid
    title: str
    url: str
    author: str = ""
    draft: bool = False
    updated: datetime | None = None
    head_sha: str = ""
    reason: str = ""  # why: "requested", "re-requested", "team backend", "approval reset" …
    project_id: int | None = None  # GitLab

    @property
    def key(self) -> tuple[str, str, str, int]:
        return (self.provider, self.host.casefold(), self.repo.casefold(), self.number)

    @property
    def ref(self) -> str:
        return f"{'!' if self.provider == 'gitlab' else '#'}{self.number}"

    def in_repo(self, provider: str, host: str, path: str) -> bool:
        """Whether it belongs to that repository (``RepoRef`` fields)."""
        return (
            provider == self.provider
            and _host_key(host) == _host_key(self.host)
            and path.casefold() == self.repo.casefold()
        )

    def change_request(self) -> ChangeRequest:
        """A minimal :class:`ChangeRequest` (the list row; details come from ``get``)."""
        return ChangeRequest(
            provider=self.provider,
            number=self.number,
            title=self.title,
            state="open",
            url=self.url,
            author=self.author,
            draft=self.draft,
            head_sha=self.head_sha,
            updated=self.updated,
            target_project_id=self.project_id,
        )


def _host_key(host: str) -> str:
    h = host.casefold().strip()
    for prefix in ("https://", "http://"):
        h = h.removeprefix(prefix)
    return h.rstrip("/").removesuffix(":443")


@dataclass(frozen=True, slots=True)
class SourceStatus:
    """One polled (tool, host) and how its last poll went."""

    tool: str
    host: str
    viewer: str | None
    where: str  # "" = the Windows CLI, else the WSL distribution
    ok: bool
    error: str = ""
    offline: bool = False
    retry_in: float | None = None  # s until the next try after failures
    count: int = 0


@dataclass(frozen=True, slots=True)
class InboxSnapshot:
    """The result of one :meth:`ReviewInbox.poll`."""

    items: tuple[WaitingReview, ...] = ()  # newest update first
    sources: tuple[SourceStatus, ...] = ()
    hint: str = ""  # why nothing is polled (CLI missing / not logged in); quiet
    polled_at: datetime | None = None

    @property
    def count(self) -> int:
        return len(self.items)

    @property
    def offline(self) -> bool:
        return bool(self.sources) and all(s.offline for s in self.sources)

    def for_repo(self, provider: str, host: str, path: str) -> list[WaitingReview]:
        return [w for w in self.items if w.in_repo(provider, host, path)]

    def keys(self) -> frozenset[tuple[str, str, str, int]]:
        return frozenset(w.key for w in self.items)


def new_items(previous: InboxSnapshot | None, current: InboxSnapshot) -> list[WaitingReview]:
    """The ones in ``current`` that were not waiting in ``previous`` (none on the first
    poll: there is nothing to compare with). Items of a host whose poll failed are kept
    from the previous snapshot by :class:`ReviewInbox`, so a failure is no "new" either."""
    if previous is None:
        return []
    old = previous.keys()
    return [w for w in current.items if w.key not in old]


# ----------------------------------------------------------------------------- decisions


def _d(v: Any) -> dict[str, Any]:
    return cast(dict[str, Any], v) if isinstance(v, dict) else {}


def _nodes(v: Any) -> list[dict[str, Any]]:
    nodes = _d(v).get("nodes")
    if not isinstance(nodes, list):
        return []
    return [n for n in cast(list[Any], nodes) if isinstance(n, dict)]


def _s(v: Any) -> str:
    return v if isinstance(v, str) else ""


def _dt(v: Any) -> datetime | None:
    if not isinstance(v, str) or not v:
        return None
    try:
        return datetime.fromisoformat(v.replace("Z", "+00:00"))
    except ValueError:
        return None


def github_waiting(
    node: Mapping[str, Any], viewer: str, *, host: str, team_requests: bool = True
) -> WaitingReview | None:
    """A ``ForgeReviewInbox`` search node → the waiting review, or None.

    * not open → None;
    * I am requested personally → waiting (GitHub drops a personal request when I submit a
      review, so it is there only when nobody asked yet or after a re-request — also one
      without new commits);
    * only a team of mine is requested (``team_requests``) → waiting unless my latest
      submitted review is at the current head commit; ``team_requests=False`` → None;
    * nothing requested any more (the search index lags behind the live node) → None.
    """
    if _s(node.get("state")).upper() != "OPEN" or not isinstance(node.get("number"), int):
        return None
    me = viewer.casefold()
    personal = False
    teams: list[str] = []
    for n in _nodes(node.get("reviewRequests")):
        rr = _d(n.get("requestedReviewer"))
        if rr.get("__typename") == "Team":
            slug = _s(rr.get("slug")) or _s(rr.get("combinedSlug"))
            if slug:
                teams.append(slug)
        elif _s(rr.get("login")).casefold() == me:
            personal = True
    mine = [
        r
        for r in _nodes(node.get("latestReviews"))
        if _s(_d(r.get("author")).get("login")).casefold() == me
        and _s(r.get("state")).upper() in _GH_DONE
    ]
    reviewed_at = _s(_d(mine[-1].get("commit")).get("oid")) if mine else ""
    head = _s(node.get("headRefOid"))
    if personal:
        reason = "re-requested" if mine else "requested"
    elif teams and team_requests:
        if reviewed_at and head and reviewed_at == head:
            return None  # my review stands for the team's request
        reason = f"team {teams[0]}" + (" (new commits)" if mine else "")
    else:
        return None
    repo = _s(_d(node.get("repository")).get("nameWithOwner"))
    return WaitingReview(
        provider="github",
        host=host,
        repo=repo,
        number=int(node["number"]),
        title=_s(node.get("title")),
        url=_s(node.get("url")),
        author=_s(_d(node.get("author")).get("login")) or "ghost",
        draft=bool(node.get("isDraft")),
        updated=_dt(node.get("updatedAt")),
        head_sha=head,
        reason=reason,
    )


def gitlab_reviewer_state(reviewers: Any, viewer: str) -> str | None:
    """My ``state`` in ``GET …/merge_requests/:iid/reviewers`` (None: not listed / a GitLab
    without reviewer states)."""
    me = viewer.casefold()
    if not isinstance(reviewers, list):
        return None
    for r in cast(list[Any], reviewers):
        rd = _d(r)
        if _s(_d(rd.get("user")).get("username")).casefold() == me:
            st = rd.get("state")
            return st if isinstance(st, str) and st else None
    return None


def gitlab_approved_by(approvals: Any, viewer: str) -> bool:
    """Whether ``GET …/approvals`` lists me in ``approved_by``."""
    me = viewer.casefold()
    for a in _d(approvals).get("approved_by") or []:
        if _s(_d(_d(a).get("user")).get("username")).casefold() == me:
            return True
    return False


def gitlab_needs_approvals(state: str | None) -> bool:
    """The approvals decide only without a reviewer state or when it says "approved" (an
    approval that a push reset is no current approval)."""
    return state not in GL_WAITING_STATES and state not in GL_DONE_STATES


def gitlab_is_waiting(state: str | None, approved: bool | None) -> tuple[bool, str]:
    """(waiting, reason) from my reviewer ``state`` (newer GitLab) and whether I am in
    ``approved_by`` (None = unknown).

    * ``unreviewed`` / ``review_started`` / ``unapproved`` → waiting (a re-request sets
      ``unreviewed`` again, even after an approval);
    * ``reviewed`` / ``requested_changes`` → not waiting (until re-requested);
    * ``approved`` → not waiting while my approval stands; waiting when it was reset;
    * no state (older GitLab) → waiting unless I approved.
    """
    if state in GL_WAITING_STATES:
        return True, "re-requested" if approved else "requested"
    if state in GL_DONE_STATES:
        return False, ""
    if state == "approved":
        if approved is False:
            return True, "approval reset"
        return False, ""
    if approved:
        return False, ""
    return True, "requested"


def gitlab_waiting(
    mr: Mapping[str, Any],
    viewer: str,
    *,
    host: str,
    state: str | None,
    approved: bool | None,
) -> WaitingReview | None:
    """A merge request of the reviewer list + my state / approval → the waiting review."""
    if _s(mr.get("state")) != "opened" or not isinstance(mr.get("iid"), int):
        return None
    me = viewer.casefold()
    reviewers = mr.get("reviewers")
    listed = isinstance(reviewers, list) and any(
        _s(_d(r).get("username")).casefold() == me for r in cast(list[Any], reviewers)
    )
    if not listed:
        return None
    waiting, reason = gitlab_is_waiting(state, approved)
    if not waiting:
        return None
    full = _s(_d(mr.get("references")).get("full"))
    repo = full.rsplit("!", 1)[0] if "!" in full else _repo_from_url(_s(mr.get("web_url")))
    pid = mr.get("project_id")
    return WaitingReview(
        provider="gitlab",
        host=host,
        repo=repo,
        number=int(mr["iid"]),
        title=_s(mr.get("title")),
        url=_s(mr.get("web_url")),
        author=_s(_d(mr.get("author")).get("username")),
        draft=bool(mr.get("draft", mr.get("work_in_progress", False))),
        updated=_dt(mr.get("updated_at")),
        head_sha=_s(mr.get("sha")),
        reason=reason,
        project_id=pid if isinstance(pid, int) else None,
    )


def _repo_from_url(url: str) -> str:
    # https://host/group/sub/project/-/merge_requests/12
    path = url.split("://", 1)[-1].split("/", 1)[-1]
    return path.split("/-/", 1)[0]


# ----------------------------------------------------------------------------- timing


def poll_interval(seconds: int | float | None) -> float | None:
    """The effective interval: None = off (0 / negative), else at least
    :data:`~.config.REVIEW_POLL_MIN`."""
    if seconds is None or seconds <= 0:
        return None
    return float(max(REVIEW_POLL_MIN, seconds))


def backoff_delay(interval: float, failures: int, retry_after: float | None = None) -> float:
    """The pause after ``failures`` failures in a row: ``interval * 2**failures``, at most
    :data:`MAX_BACKOFF` (or the interval when that is longer), at least ``retry_after``."""
    if failures <= 0:
        delay = interval
    else:
        delay = min(interval * 2 ** min(failures, 16), max(MAX_BACKOFF, interval))
    return max(delay, retry_after or 0.0)


def is_network_error(exc: BaseException) -> bool:
    """Offline / host unreachable (rather than an answer from the host)."""
    if isinstance(exc, ForgeTimeout):
        return True
    if isinstance(exc, ForgeError) and exc.status is None:
        return bool(_NETWORK_RE.search(f"{exc.stderr}\n{exc.api_message}"))
    return False


# ----------------------------------------------------------------------------- the poller


@dataclass(slots=True)
class _MrDetail:
    reviewers_etag: str | None = None
    state: str | None = None
    no_states: bool = False  # …/reviewers is missing (very old GitLab)
    approvals_etag: str | None = None
    approved: bool | None = None
    version: tuple[str, str] | None = None  # (updated_at, sha) it was checked for
    checked_at: float = 0.0


@dataclass(slots=True)
class _Source:
    tool: str
    host: str
    cli: ForgeCli
    where: str = ""  # WSL distribution, "" = Windows
    viewer: str | None = None
    etag: str | None = None  # GitLab list
    mrs: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])
    details: dict[Any, _MrDetail] = field(default_factory=dict[Any, _MrDetail])
    items: tuple[WaitingReview, ...] = ()
    ok: bool = False
    polled: bool = False
    failures: int = 0
    retry_at: float = 0.0
    error: str = ""
    offline: bool = False

    @property
    def key(self) -> tuple[str, str]:
        return self.tool, _host_key(self.host)


class ReviewInbox:
    """Polls every logged-in host of ``gh`` / ``glab`` for review requests waiting for me.

    Use from the AsyncRuntime loop only. The caller schedules :meth:`poll` (every
    :func:`poll_interval` seconds); hosts in back-off are skipped until their time.
    """

    def __init__(
        self,
        gh: ForgeCli,
        glab: ForgeCli,
        settings: ForgeSettings | None = None,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.gh = gh
        self.glab = glab
        self.settings = settings or ForgeSettings()
        self.clock = clock
        self._roots: dict[str, str] = {}  # distro (casefold) → one repository root there
        self._sources: dict[tuple[str, str], _Source] = {}
        self._discovered_at: float | None = None
        self._hint = ""
        self._last: InboxSnapshot | None = None

    # -- configuration ---------------------------------------------------------------------
    def update_settings(self, settings: ForgeSettings) -> None:
        old = self.settings
        self.settings = settings
        if settings.review_team_requests != old.review_team_requests:
            for s in self._sources.values():
                if s.tool == "gh":
                    s.retry_at = 0.0
        self.rediscover()

    def set_roots(self, roots: Iterable[str]) -> None:
        """Repository roots the window(s) know: a WSL one adds that distribution's CLIs
        (when ``forge.<tool>_wsl_mode`` is ``"inside"``)."""
        found: dict[str, str] = {}
        for r in roots:
            parts = wsl_parts(r)
            if parts is not None:
                found.setdefault(parts[0].casefold(), r)
        if set(found) - set(self._roots):
            self._discovered_at = None  # a new distribution: look for its CLIs
        self._roots.update(found)

    def is_new_distribution(self, root: str) -> bool:
        """``root`` is a repository inside a WSL distribution the inbox has not looked at
        yet — its CLIs (e.g. a glab installed only there) are not polled until it has."""
        parts = wsl_parts(root)
        return parts is not None and parts[0].casefold() not in self._roots

    def rediscover(self) -> None:
        """Read the CLIs' hosts again on the next poll (login / settings changed)."""
        self._discovered_at = None

    @property
    def sources(self) -> list[tuple[str, str, str | None]]:
        """(tool, host, viewer) of every polled host (tests, status report)."""
        return [(s.tool, s.host, s.viewer) for s in self._sources.values()]

    # -- discovery -------------------------------------------------------------------------
    def _discovery_due(self, now: float) -> bool:
        if self._discovered_at is None:
            return True
        return bool(self._sources) and now - self._discovered_at >= REDISCOVER

    async def _contexts(self, cli: ForgeCli) -> list[tuple[str, ForgeCli]]:
        out: list[tuple[str, ForgeCli]] = [("", cli)]
        for root in self._roots.values():
            bound = cli.at(root)
            target = await bound.wsl_target(root)
            if target is not None:
                out.append((target[0], bound))
        return out

    async def _discover(self) -> None:
        missing: list[str] = []
        logged_out: list[str] = []
        found: dict[tuple[str, str], _Source] = {}
        for tool, cli in (("gh", self.gh), ("glab", self.glab)):
            usable = False
            for where, c in await self._contexts(cli):
                try:
                    hosts = await c.logged_in_hosts()
                except ForgeToolNotFound:
                    continue
                except ForgeException as e:
                    log.info("review requests: %s auth status failed: %s", tool, e)
                    usable = True
                    continue
                usable = True
                for st in hosts:
                    if not st.logged_in:
                        logged_out.append(f"{tool} auth login --hostname {st.host}")
                        continue
                    key = (tool, _host_key(st.host))
                    if key in found:
                        continue  # the same host through another CLI (Windows first)
                    old = self._sources.get(key)
                    if old is not None and old.where == where:
                        old.cli = c
                        found[key] = old
                    else:
                        found[key] = _Source(tool, st.host, c, where=where)
                if not hosts:
                    logged_out.append(f"{tool} auth login")
            if not usable:
                missing.append(tool)
        self._sources = found
        self._discovered_at = self.clock()
        if found:
            self._hint = ""
        elif logged_out:
            self._hint = "Not logged in — run `" + "` / `".join(dict.fromkeys(logged_out)) + "`"
        elif missing:
            self._hint = " and ".join(missing) + " not found"
        else:
            self._hint = "No GitHub / GitLab login found"

    # -- polling ---------------------------------------------------------------------------
    async def poll(self, *, force: bool = False) -> InboxSnapshot:
        """Poll every host that is due (``force``: also those in back-off) → the combined
        snapshot. Never raises for a host's failure (it keeps its last items)."""
        now = self.clock()
        if force or self._discovery_due(now):
            await self._discover()
        interval = poll_interval(self.settings.review_poll_seconds) or float(REVIEW_POLL_MIN)
        due = [s for s in self._sources.values() if force or s.retry_at <= now]
        if due:
            await asyncio.gather(*(self._poll_source(s, interval) for s in due))
        return self._snapshot()

    async def _poll_source(self, s: _Source, interval: float) -> None:
        try:
            if s.tool == "gh":
                items = await self._github(s)
            else:
                items = await self._gitlab(s)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            s.failures += 1
            s.ok = False
            s.offline = is_network_error(e)
            ra = e.retry_after if isinstance(e, ForgeError) else None
            delay = backoff_delay(interval, s.failures, ra)
            s.retry_at = self.clock() + delay
            s.error = _short(e)
            if isinstance(e, ForgeAuthError):
                self.rediscover()  # logged out meanwhile?
            level = logging.INFO if isinstance(e, (ForgeException, OSError)) else logging.ERROR
            log.log(level, "review requests from %s %s failed: %s", s.tool, s.host, e)
            return
        s.items = tuple(items)
        s.ok = s.polled = True
        s.failures = 0
        s.error = ""
        s.offline = False
        s.retry_at = self.clock() + interval * 0.9  # the caller's timer decides; no early skip

    def _snapshot(self) -> InboxSnapshot:
        seen: dict[tuple[str, str, str, int], WaitingReview] = {}
        for s in self._sources.values():
            for w in s.items:
                seen.setdefault(w.key, w)
        items = sorted(
            seen.values(),
            key=lambda w: w.updated or datetime.min.replace(tzinfo=UTC),
            reverse=True,
        )
        now = self.clock()
        sources = tuple(
            SourceStatus(
                s.tool,
                s.host,
                s.viewer,
                s.where,
                s.ok,
                s.error,
                s.offline,
                max(0.0, s.retry_at - now) if s.failures else None,
                len(s.items),
            )
            for s in self._sources.values()
        )
        snap = InboxSnapshot(tuple(items), sources, self._hint, datetime.now(UTC))
        self._last = snap
        return snap

    # -- GitHub ----------------------------------------------------------------------------
    async def _github(self, s: _Source) -> list[WaitingReview]:
        qual = (
            "review-requested:@me"
            if self.settings.review_team_requests
            else ("user-review-requested:@me")
        )
        query = f"is:pr is:open {qual} archived:false sort:updated-desc"
        items: list[WaitingReview] = []
        after: str | None = None
        for _ in range(GITHUB_MAX_PAGES):
            data = await s.cli.graphql(
                Q_INBOX, {"query": query, "first": GITHUB_PAGE, "after": after}, host=s.host
            )
            viewer = _s(_d(data.get("viewer")).get("login"))
            if viewer:
                s.viewer = viewer
            if not s.viewer:
                raise ForgeException(f"gh: no viewer login for {s.host}")
            conn = _d(data.get("search"))
            for node in _nodes(conn):
                w = github_waiting(
                    node,
                    s.viewer,
                    host=s.host,
                    team_requests=self.settings.review_team_requests,
                )
                if w is not None:
                    items.append(w)
            info = _d(conn.get("pageInfo"))
            after = _s(info.get("endCursor")) if info.get("hasNextPage") else None
            if not after:
                break
        return items

    # -- GitLab ----------------------------------------------------------------------------
    async def _gitlab(self, s: _Source) -> list[WaitingReview]:
        if s.viewer is None:
            user = await s.cli.api("user", host=s.host)
            name = _s(_d(user).get("username"))
            if not name:
                raise ForgeException(f"glab: no username for {s.host}")
            s.viewer = name
        viewer = s.viewer
        params = {
            "scope": "all",
            "state": "opened",
            "reviewer_username": viewer,
            "per_page": GITLAB_PER_PAGE,
            "order_by": "updated_at",
            "sort": "desc",
        }
        resp = await s.cli.api_conditional(
            f"merge_requests?{urlencode(params)}", host=s.host, etag=s.etag
        )
        if not resp.not_modified:
            data = resp.data
            s.mrs = (
                [m for m in cast(list[Any], data) if isinstance(m, dict)]
                if isinstance(data, list)
                else []
            )
            s.etag = resp.etag
        sem = asyncio.Semaphore(GITLAB_CONCURRENCY)

        async def one(mr: dict[str, Any]) -> WaitingReview | None:
            async with sem:
                state, approved = await self._gitlab_detail(s, mr, viewer)
            return gitlab_waiting(mr, viewer, host=s.host, state=state, approved=approved)

        results = await asyncio.gather(*(one(m) for m in s.mrs))
        live = {m.get("id") for m in s.mrs}
        for k in [k for k in s.details if k not in live]:
            del s.details[k]
        return [w for w in results if w is not None]

    async def _gitlab_detail(
        self, s: _Source, mr: Mapping[str, Any], viewer: str
    ) -> tuple[str | None, bool | None]:
        """My reviewer state and approval of one merge request (conditional GETs). Not asked
        again while the merge request's ``updated_at`` / ``sha`` stay the same (a review,
        an approval, a re-request or a push add a system note, which updates it), except
        every :data:`GITLAB_REVALIDATE` seconds."""
        d = s.details.setdefault(mr.get("id"), _MrDetail())
        version = (_s(mr.get("updated_at")), _s(mr.get("sha")))
        now = self.clock()
        if d.version == version and now - d.checked_at < GITLAB_REVALIDATE:
            return d.state, d.approved
        base = f"projects/{mr.get('project_id')}/merge_requests/{mr.get('iid')}"
        if not d.no_states:
            try:
                r = await s.cli.api_conditional(
                    f"{base}/reviewers", host=s.host, etag=d.reviewers_etag
                )
            except ForgeNotFound:
                d.no_states = True
                d.state = None
            else:
                if not r.not_modified:
                    d.state = gitlab_reviewer_state(r.data, viewer)
                    d.reviewers_etag = r.etag
        if gitlab_needs_approvals(d.state):
            try:
                a = await s.cli.api_conditional(
                    f"{base}/approvals", host=s.host, etag=d.approvals_etag
                )
            except ForgeNotFound:
                d.approved = None
            else:
                if not a.not_modified:
                    d.approved = gitlab_approved_by(a.data, viewer)
                    d.approvals_etag = a.etag
        d.version, d.checked_at = version, now
        return d.state, d.approved


def _short(e: BaseException) -> str:
    if isinstance(e, ForgeRateLimited):
        return "rate limited"
    if is_network_error(e):
        return "offline"
    if isinstance(e, ForgeError):
        return e.summary
    return str(e) or type(e).__name__


def describe(snapshot: InboxSnapshot) -> str:
    """One line about the sources (the counter's tooltip / the command's message)."""
    parts: list[str] = []
    for s in snapshot.sources:
        who = f"{s.viewer}@{s.host}" if s.viewer else s.host
        where = f" (WSL {s.where})" if s.where else ""
        if s.ok:
            parts.append(f"{s.tool} {who}{where}: {s.count}")
        else:
            wait = f", retry in {int(s.retry_in // 60) + 1} min" if s.retry_in else ""
            parts.append(f"{s.tool} {who}{where}: {s.error or 'failed'}{wait}")
    if not parts:
        return snapshot.hint or "No GitHub / GitLab login found"
    return " · ".join(parts)


def merge_items(
    rows: Sequence[ChangeRequest], waiting: Sequence[WaitingReview], *, add_missing: bool
) -> tuple[list[ChangeRequest], set[int]]:
    """The pane's list with the waiting ones first (in their order, newest update first),
    then the others in their order; ``add_missing`` adds waiting ones the page lacks.
    Returns (rows, numbers that are waiting)."""
    numbers = {w.number for w in waiting}
    by_number = {c.number: c for c in rows}
    top: list[ChangeRequest] = []
    for w in waiting:
        c = by_number.get(w.number)
        if c is not None:
            top.append(c)
        elif add_missing:
            top.append(w.change_request())
    rest = [c for c in rows if c.number not in numbers]
    return top + rest, numbers


__all__ = [
    "GL_DONE_STATES",
    "GL_WAITING_STATES",
    "InboxSnapshot",
    "ReviewInbox",
    "SourceStatus",
    "WaitingReview",
    "backoff_delay",
    "describe",
    "github_waiting",
    "gitlab_approved_by",
    "gitlab_is_waiting",
    "gitlab_needs_approvals",
    "gitlab_reviewer_state",
    "gitlab_waiting",
    "is_network_error",
    "merge_items",
    "new_items",
    "poll_interval",
]
