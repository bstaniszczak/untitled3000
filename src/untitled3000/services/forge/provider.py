"""``ForgeRepo``: one repository on a code review host — the UI-facing async API.

One subclass per provider (:class:`~untitled3000.services.forge.github.GitHubRepo` via
``gh``, :class:`~untitled3000.services.forge.gitlab.GitLabRepo` via ``glab``); this base
class holds what both share: the current branch, creating a change request from it (with
the push check), and mapping review positions between the change request's diff and the
working tree / editor buffer. Get instances from
:meth:`~untitled3000.services.forge.service.ForgeService.open`.

All methods are coroutines for the AsyncRuntime loop. Line numbers are 1-based.
"""

from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from untitled3000.core.gitdiff import DiffLine
from untitled3000.core.review_lines import LineMap, find_diff_line, old_line_outside_hunks
from untitled3000.services.forge.errors import (
    BranchNotPushed,
    ForgeException,
    ForgeNotLoggedIn,
    NotInDiff,
)
from untitled3000.services.forge.models import (
    AuthStatus,
    ChangedFile,
    ChangeRequest,
    Comment,
    CreateResult,
    DiffPosition,
    LineEdit,
    LineKind,
    ListFilter,
    MergeMethod,
    Page,
    PendingReview,
    ProviderKind,
    ReviewThread,
    Side,
    ThreadLocation,
    Verdict,
)
from untitled3000.services.forge.remotes import RepoRef, parse_remote_url
from untitled3000.services.forge.runner import ForgeCli
from untitled3000.services.forge.suggestions import suggestion_edit
from untitled3000.services.git.errors import GitException
from untitled3000.services.git.repo import GitRepo

if TYPE_CHECKING:
    from untitled3000.core.patch_lines import PatchMap
    from untitled3000.services.forge.patch import PatchThread


@dataclass(frozen=True, slots=True)
class BranchInfo:
    """The checked-out branch and where it is pushed."""

    name: str
    remote: str | None = None  # branch.<name>.remote
    remote_branch: str | None = None  # branch.<name>.merge without refs/heads/
    upstream: str | None = None  # "origin/feature"
    ahead: int | None = None
    behind: int | None = None
    oid: str = ""


class ForgeRepo(ABC):
    kind: ProviderKind
    #: The host accepts comments on unchanged lines outside the diff hunks (GitLab).
    comments_outside_diff: bool = False
    #: The host has un-approve (GitLab).
    can_unapprove: bool = False
    #: The host has "request changes" as a review verdict through its API (GitHub).
    can_request_changes: bool = True

    def __init__(self, cli: ForgeCli, ref: RepoRef, git: GitRepo, *, list_limit: int = 30):
        self.cli = cli
        self.ref = ref
        self.git = git
        self.list_limit = max(1, list_limit)
        self._viewer: str | None = None
        self._auth: AuthStatus | None = None
        self._files: dict[tuple[int, str], list[ChangedFile]] = {}
        #: file text per (commit, path): a commit never changes (W-19)
        self._texts: dict[tuple[str, str], str] = {}
        #: line maps per (commit, path, hash of the current text); newest last
        self._maps: dict[tuple[str, str, int], LineMap] = {}
        self._remote_urls: dict[str, tuple[str, ...]] = {}

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self.ref.host}/{self.ref.path})"

    @property
    def host(self) -> str:
        return self.ref.host

    # ------------------------------------------------------------------ auth / identity

    async def auth_status(self) -> AuthStatus:
        """The CLI's login state for this host (not cached)."""
        st = await self.cli.auth_status(self.ref.host)
        self._auth = st if st.logged_in else None
        if st.user:
            self._viewer = self._viewer or st.user
        return st

    async def ensure_auth(self) -> AuthStatus:
        """Raises :class:`ForgeNotLoggedIn` (with a login hint) unless logged in; cached."""
        if self._auth is not None:
            return self._auth
        st = await self.auth_status()
        if not st.logged_in:
            raise ForgeNotLoggedIn(self.cli.tool, self.ref.host, st.detail)
        return st

    @abstractmethod
    async def viewer(self) -> str:
        """Login / username of the account the CLI uses (cached)."""

    @abstractmethod
    async def default_branch(self) -> str:
        """The repository's default branch (the default target of a new change request)."""

    # ------------------------------------------------------------------ change requests

    @abstractmethod
    async def list_change_requests(
        self, filter: ListFilter = "open", *, limit: int | None = None, cursor: str | None = None
    ) -> Page[ChangeRequest]:
        """Newest-updated first. ``filter``: ``open`` (all open), ``mine`` (open, authored by
        the viewer), ``review_requested`` (open, the viewer is a requested reviewer),
        ``assigned``, ``closed``, ``merged``, ``all``. ``cursor`` = ``page.next_cursor``."""

    @abstractmethod
    async def get(self, number: int) -> ChangeRequest:
        """Full details (reviewers, reviews, checks / pipeline jobs, diff refs)."""

    @abstractmethod
    async def find_by_branch(
        self, branch: str, *, source_path: str | None = None
    ) -> ChangeRequest | None:
        """The change request whose source is ``branch`` (open first, else the most recently
        updated closed / merged one); ``source_path`` = the repository the branch lives in
        (``owner/repo`` of a fork), default: this repository."""

    async def current(self) -> ChangeRequest | None:
        """The change request of the checked-out branch (None: detached HEAD, no PR/MR)."""
        info = await self.branch_info()
        if info is None:
            return None
        branch = info.remote_branch or info.name
        await self._load_remotes()
        source = self._remote_path(info.remote) if info.remote else None
        found = await self.find_by_branch(branch, source_path=source)
        if found is None:
            return None
        return await self.get(found.number)

    @abstractmethod
    async def files(self, cr: ChangeRequest) -> list[ChangedFile]:
        """Changed files with their patches (cached per head commit; see :meth:`file`)."""

    async def file(self, cr: ChangeRequest, path: str) -> ChangedFile | None:
        """The changed file ``path`` (new or old path) of ``cr``."""
        for f in await self._cached_files(cr):
            if f.path == path or f.old_path == path:
                return f
        return None

    async def cached_files(self, cr: ChangeRequest) -> list[ChangedFile]:
        """:meth:`files`, fetched once per head commit (a refresh that finds the same head
        does not ask the host again, W-19)."""
        return await self._cached_files(cr)

    async def _cached_files(self, cr: ChangeRequest) -> list[ChangedFile]:
        if not cr.head_sha:
            return await self.files(cr)
        key = (cr.number, cr.head_sha)
        if key not in self._files:
            for old in [k for k in self._files if k[0] == cr.number]:
                del self._files[old]  # the head moved: the old patches are dead weight
            self._files[key] = await self.files(cr)
        return self._files[key]

    @abstractmethod
    async def threads(self, cr: ChangeRequest) -> list[ReviewThread]:
        """Review threads (line / file comments) with all their comments, the viewer's
        pending ones included (``Comment.pending``)."""

    @abstractmethod
    async def comments(self, cr: ChangeRequest) -> list[Comment]:
        """The conversation (comments not attached to code), oldest first."""

    @abstractmethod
    async def set_draft(self, cr: ChangeRequest, draft: bool) -> ChangeRequest:
        """Mark as draft / ready for review."""

    @abstractmethod
    async def checkout(self, cr: ChangeRequest) -> str:
        """Check out the change request's branch locally; returns the local branch name."""

    @abstractmethod
    async def merge(
        self,
        cr: ChangeRequest,
        method: MergeMethod = "merge",
        *,
        delete_branch: bool = False,
    ) -> None:
        """Merge on the host (the UI asks first). Guarded by ``cr.head_sha``: fails when the
        branch moved since the change request was loaded."""

    # ------------------------------------------------------------------ create

    async def branch_info(self) -> BranchInfo | None:
        """The checked-out branch (None when HEAD is detached / unborn)."""
        branches = await self.git.branches(remotes=False)
        cur = next((b for b in branches if b.current), None)
        if cur is None:
            return None
        remote = await self._config(f"branch.{cur.name}.remote")
        merge = await self._config(f"branch.{cur.name}.merge")
        return BranchInfo(
            cur.name,
            remote if remote and remote != "." else None,
            merge.removeprefix("refs/heads/") if merge else None,
            cur.upstream if not cur.upstream_gone else None,
            cur.ahead,
            cur.behind,
            cur.oid,
        )

    async def _config(self, key: str) -> str | None:
        out = await self.git.git("config", "--get", key, ok=(0, 1))
        return out.text.strip() or None

    def _remote_path(self, remote: str | None) -> str | None:
        """``owner/repo`` of a remote (from the cached remote list), None if unknown."""
        if remote is None:
            return None
        for url in self._remote_urls.get(remote, ()):
            parsed = parse_remote_url(url)
            if parsed is not None:
                return parsed.path
        if remote not in self._remote_urls:  # branch.<b>.remote may be a URL (fork checkout)
            parsed = parse_remote_url(remote)
            if parsed is not None:
                return parsed.path
        return None

    async def _load_remotes(self) -> None:
        """Push URL first (where the branch goes), then the fetch URL (a local push URL,
        e.g. a mirror, says nothing about the host)."""
        self._remote_urls = {
            r.name: tuple(u for u in (r.push_url, r.fetch_url) if u)
            for r in await self.git.remotes()
        }

    async def create(
        self,
        title: str,
        body: str = "",
        *,
        base: str | None = None,
        draft: bool = False,
        reviewers: Sequence[str] = (),
        labels: Sequence[str] = (),
        push: bool = False,
    ) -> CreateResult:
        """Open a change request from the checked-out branch into ``base`` (default: the
        repository's default branch).

        The branch must be on the remote: without an upstream branch, or with unpushed
        commits, this raises :class:`BranchNotPushed` — unless ``push=True``, which pushes
        it first (``git push --set-upstream <remote> <branch>``, logged by the git runner).
        Reviewers / labels that cannot be set are reported in ``CreateResult.warnings``
        (the change request exists by then).
        """
        if not title.strip():
            raise ForgeException("a title is required")
        info = await self.branch_info()
        if info is None:
            raise ForgeException("HEAD is detached: check out a branch first")
        target = base or await self.default_branch()
        if (info.remote_branch or info.name) == target and info.remote in (None, self.ref.remote):
            raise ForgeException(f"the branch {target!r} is the target branch")
        pushed = False
        if info.upstream is None or info.remote is None:
            if not push:
                raise BranchNotPushed(info.name, "no_upstream")
            await self.git.push(self.ref.remote or None, info.name, set_upstream=True)
            pushed = True
            info = await self.branch_info() or info
        elif info.ahead:
            if not push:
                raise BranchNotPushed(info.name, "ahead", info.ahead)
            await self.git.push(info.remote, f"{info.name}:{info.remote_branch or info.name}")
            pushed = True
        head_branch = info.remote_branch or info.name
        await self._load_remotes()
        source_path = self._remote_path(info.remote) or self.ref.path
        return await self._create(
            head_branch,
            source_path,
            target,
            title=title.strip(),
            body=body,
            draft=draft,
            reviewers=tuple(r.strip().lstrip("@") for r in reviewers if r.strip()),
            labels=tuple(lb.strip() for lb in labels if lb.strip()),
            pushed=pushed,
        )

    @abstractmethod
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
    ) -> CreateResult: ...

    # ------------------------------------------------------------------ comments / reviews

    @abstractmethod
    async def add_comment(
        self,
        cr: ChangeRequest,
        position: DiffPosition,
        body: str,
        *,
        review: PendingReview | None = None,
    ) -> Comment:
        """A new review thread at ``position`` (see :meth:`position_for`). With ``review``
        (from :meth:`start_review` / :meth:`pending_review`) it becomes part of the pending
        review (``Comment.pending``); without, it is published at once."""

    @abstractmethod
    async def reply(
        self,
        cr: ChangeRequest,
        thread: ReviewThread,
        body: str,
        *,
        review: PendingReview | None = None,
    ) -> Comment:
        """Reply to a thread (published at once, or pending with ``review``)."""

    @abstractmethod
    async def set_resolved(self, cr: ChangeRequest, thread: ReviewThread, resolved: bool) -> None:
        """Resolve / unresolve a thread."""

    @abstractmethod
    async def add_general_comment(self, cr: ChangeRequest, body: str) -> Comment:
        """A conversation comment (not attached to code)."""

    @abstractmethod
    async def edit_comment(self, cr: ChangeRequest, comment: Comment, body: str) -> None: ...

    @abstractmethod
    async def delete_comment(self, cr: ChangeRequest, comment: Comment) -> None: ...

    @abstractmethod
    async def pending_review(self, cr: ChangeRequest) -> PendingReview | None:
        """The viewer's unsubmitted review, if any."""

    @abstractmethod
    async def start_review(self, cr: ChangeRequest) -> PendingReview:
        """Start (or return the existing) pending review."""

    @abstractmethod
    async def submit_review(
        self, cr: ChangeRequest, review: PendingReview | None, verdict: Verdict, body: str = ""
    ) -> tuple[str, ...]:
        """Publish the pending review (``None``: a review without line comments) with
        approve / request changes / comment; returns warnings (e.g. a verdict the host does
        not support through its API)."""

    @abstractmethod
    async def discard_review(self, cr: ChangeRequest, review: PendingReview) -> None:
        """Delete the pending review and its comments."""

    @abstractmethod
    async def approve(self, cr: ChangeRequest) -> None: ...

    @abstractmethod
    async def unapprove(self, cr: ChangeRequest) -> None:
        """GitLab only (:attr:`can_unapprove`); GitHub raises ForgeUnsupported."""

    # ------------------------------------------------------------------ line mapping

    async def _text_at(self, commit: str | None, path: str) -> str | None:
        if not commit:
            return None
        cached = self._texts.get((commit, path))
        if cached is not None:
            return cached
        try:
            data = await self.git.show(commit, path)
        except GitException:
            return None
        if data is None:
            return None
        text = data.decode("utf-8", "replace")
        if len(self._texts) >= 64:
            del self._texts[next(iter(self._texts))]
        self._texts[(commit, path)] = text
        return text

    def _line_map(self, commit: str, path: str, base: str, current: str) -> LineMap:
        """The diff of ``base`` against ``current``, once per (commit, file, text): the
        threads of one file share it instead of diffing the whole file each."""
        key = (commit, path, hash(current))
        lm = self._maps.get(key)
        if lm is None:
            lm = LineMap.from_texts(base, current)
            if len(self._maps) >= 32:
                del self._maps[next(iter(self._maps))]
            self._maps[key] = lm
        return lm

    async def _current_text(self, path: str, text: str | None) -> str | None:
        if text is not None:
            return text
        p = self.git.abspath(path)

        def read() -> str | None:
            try:
                return p.read_bytes().decode("utf-8", "replace")
            except OSError:
                return None

        return await asyncio.to_thread(read)

    async def map_thread(
        self, cr: ChangeRequest, thread: ReviewThread, *, text: str | None = None
    ) -> ThreadLocation:
        """Where ``thread`` is in the current version of its file: the working-tree file, or
        ``text`` (an editor buffer, possibly unsaved).

        New-side threads map from the change request's head commit (or, when outdated, from
        the commit the comment was made on) to the current text; old-side threads go through
        the change request's diff first (a removed line lands on the line that replaced it /
        follows it, ``exact=False``). Needs the commits locally (after fetch / checkout);
        otherwise ``line`` is None and ``reason`` says why.
        """
        if thread.path is None:
            return ThreadLocation("", None, reason="the thread is not attached to a file")
        path = thread.path
        current = await self._current_text(path, text)
        if current is None:
            return ThreadLocation(
                path, None, outdated=thread.outdated, reason="the file does not exist locally"
            )
        if thread.side == "old":
            return await self._map_old_side(cr, thread, path, current)
        use_original = thread.outdated or thread.line is None
        commit = thread.commit if use_original else cr.head_sha or thread.commit
        line = thread.original_line if use_original else thread.line
        start = thread.original_start_line if use_original else thread.start_line
        if line is None:
            return ThreadLocation(
                path, None, outdated=thread.outdated, reason="the comment is on the whole file"
            )
        base = await self._text_at(commit, path)
        if base is None:
            return ThreadLocation(
                path,
                None,
                outdated=thread.outdated,
                reason="the commented commit is not available locally (fetch or check out "
                "the branch)",
            )
        lm = self._line_map(commit or "", path, base, current)
        m = lm.forward(line)
        s = lm.forward(start) if start is not None and start != line else None
        return ThreadLocation(
            path,
            m.line,
            s.line if s else None,
            exact=m.exact and (s.exact if s else True),
            outdated=thread.outdated,
        )

    async def _map_old_side(
        self, cr: ChangeRequest, thread: ReviewThread, path: str, current: str
    ) -> ThreadLocation:
        line = thread.original_line if thread.line is None else thread.line
        if line is None:
            return ThreadLocation(path, None, outdated=thread.outdated, reason="no line")
        f = await self.file(cr, path)
        hunks = f.hunks() if f else ()
        to_head = LineMap.from_hunks(hunks)
        ref = find_diff_line(hunks, line, "old")
        if ref is not None and ref.line.new_lineno is not None:
            head_line, exact = ref.line.new_lineno, True
        else:
            m = to_head.forward(line)
            head_line, exact = m.line, False
        head = await self._text_at(cr.head_sha, path)
        if head is None:
            return ThreadLocation(
                path,
                None,
                outdated=thread.outdated,
                reason="the change request's head commit is not available locally",
            )
        m2 = self._line_map(cr.head_sha, path, head, current).forward(head_line)
        return ThreadLocation(path, m2.line, None, exact and m2.exact, thread.outdated)

    async def position_for(
        self,
        cr: ChangeRequest,
        path: str,
        line: int,
        *,
        start_line: int | None = None,
        text: str | None = None,
    ) -> DiffPosition:
        """The diff position for a new comment on ``line`` (``start_line..line`` for a
        range) of the current text of ``path`` (working tree, or ``text`` = the buffer).

        Raises :class:`NotInDiff` when the host would refuse it: the file is not part of the
        change request, the line was changed locally (not pushed), or — on GitHub — the line
        is not inside the diff's hunks (changed lines and the few context lines around
        them), or a range spans two hunks.
        """
        if start_line is not None and start_line > line:
            start_line, line = line, start_line
        if start_line == line:
            start_line = None
        f = await self.file(cr, path)
        if f is None:
            raise NotInDiff(path, line, "the file is not changed in this change request")
        if f.status == "deleted":
            raise NotInDiff(path, line, "the file is deleted in this change request")
        head = await self._text_at(cr.head_sha, path)
        if head is None:
            raise ForgeException(
                "the change request's head commit is not available locally (fetch or check "
                "out the branch first)"
            )
        current = await self._current_text(path, text)
        if current is None:
            raise NotInDiff(path, line, "the file does not exist locally")
        lm = LineMap.from_texts(head, current)
        hunks = f.hunks()

        def resolve(cur_line: int) -> tuple[int, DiffLine | None, int | None]:
            if lm.changed_in_b(cur_line):
                raise NotInDiff(
                    path, cur_line, "the line was changed locally (it is not in the pushed version)"
                )
            h = lm.backward(cur_line).line
            ref = find_diff_line(hunks, h, "new")
            if ref is None:
                if not self.comments_outside_diff:
                    raise NotInDiff(
                        path,
                        cur_line,
                        "GitHub accepts comments only on lines of the pull request's diff "
                        "(changed lines and the lines around them)",
                    )
                return h, None, None
            return h, ref.line, ref.hunk

        h_end, d_end, hunk_end = resolve(line)
        h_start = d_start = hunk_start = None
        if start_line is not None:
            h_start, d_start, hunk_start = resolve(start_line)
            if not self.comments_outside_diff and hunk_start != hunk_end:
                raise NotInDiff(path, line, "a multi-line comment must stay within one hunk")
        old_end = d_end.old_lineno if d_end else old_line_outside_hunks(hunks, h_end)
        kind_end: LineKind = d_end.kind if d_end else " "
        start_old = None
        kind_start: LineKind = " "
        if h_start is not None:
            start_old = d_start.old_lineno if d_start else old_line_outside_hunks(hunks, h_start)
            kind_start = d_start.kind if d_start else " "
        side: Side = "new"
        return DiffPosition(
            path=f.path,
            side=side,
            line=h_end,
            old_path=f.old_path,
            start_line=h_start,
            start_side=side if h_start is not None else None,
            old_line=old_end,
            new_line=h_end,
            start_old_line=start_old,
            start_new_line=h_start,
            kind=kind_end,
            start_kind=kind_start,
            head_sha=cr.head_sha,
            base_sha=cr.base_sha,
            start_sha=cr.start_sha or cr.base_sha,
            in_diff=d_end is not None and (h_start is None or d_start is not None),
        )

    async def threads_in_patch(
        self,
        cr: ChangeRequest,
        pmap: PatchMap,
        files: Sequence[ChangedFile],
        threads: Sequence[ReviewThread],
    ) -> list[PatchThread]:
        """``threads`` placed on the rows of a diff tab showing ``files`` of ``cr`` (read at
        ``cr.head_sha``); see :mod:`untitled3000.services.forge.patch`. GitLab threads of
        another version are checked against the commented line's text, read from the
        commits locally (``git show``; not placed when the commit is missing)."""
        from untitled3000.services.forge.patch import needs_text, place_threads

        texts: dict[str, str | None] = {}
        for t in threads:
            if needs_text(t, cr.head_sha):
                texts[t.id] = await self._commented_line(t)
        return place_threads(pmap, files, threads, head_sha=cr.head_sha, texts=texts)

    async def _commented_line(self, t: ReviewThread) -> str | None:
        p = t.position
        line = t.original_line or t.line
        if p is None or not line or t.path is None:
            return None
        if t.side == "old":
            commit, path = p.base_sha, t.old_path or p.old_path or t.path
        else:
            commit, path = p.head_sha, t.path
        text = await self._text_at(commit, path)
        if text is None:
            return None
        rows = text.splitlines()
        return rows[line - 1] if 0 < line <= len(rows) else None

    async def suggestion_edit(
        self,
        cr: ChangeRequest,
        thread: ReviewThread,
        comment: Comment,
        *,
        index: int = 0,
        text: str | None = None,
    ) -> LineEdit:
        """The edit that applies suggestion ``index`` of ``comment`` to the current text
        (working tree or ``text``). Committing it is the user's job. ``exact=False`` when
        the commented code changed since (the UI should confirm)."""
        if not comment.suggestions:
            raise ForgeException("the comment has no suggestion")
        s = comment.suggestions[min(max(index, 0), len(comment.suggestions) - 1)]
        loc = await self.map_thread(cr, thread, text=text)
        if loc.line is None:
            raise ForgeException(f"cannot place the suggestion: {loc.reason}")
        current = await self._current_text(loc.path, text) or ""
        count = len(current.splitlines())
        return suggestion_edit(
            loc.path,
            s,
            loc.start_line,
            loc.line,
            exact=loc.exact and not thread.outdated,
            line_count=count,
        )


def position_from_diff(
    cr: ChangeRequest,
    file: ChangedFile,
    end: DiffLine,
    start: DiffLine | None = None,
) -> DiffPosition:
    """The position of a comment on diff line(s) shown in a diff view (also removed lines,
    which the working tree does not have). ``end`` / ``start`` come from
    ``file.hunks()[i].lines``."""

    def side_line(d: DiffLine) -> tuple[Side, int]:
        if d.kind == "-":
            assert d.old_lineno is not None
            return "old", d.old_lineno
        assert d.new_lineno is not None
        return "new", d.new_lineno

    side, line = side_line(end)
    s_side, s_line = side_line(start) if start is not None else (None, None)
    return DiffPosition(
        path=file.path,
        side=side,
        line=line,
        old_path=file.old_path,
        start_line=s_line,
        start_side=s_side,
        old_line=end.old_lineno,
        new_line=end.new_lineno,
        start_old_line=start.old_lineno if start else None,
        start_new_line=start.new_lineno if start else None,
        kind=end.kind,
        start_kind=start.kind if start else " ",
        head_sha=cr.head_sha,
        base_sha=cr.base_sha,
        start_sha=cr.start_sha or cr.base_sha,
    )
