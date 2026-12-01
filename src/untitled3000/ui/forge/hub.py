"""App-level owner of the code review state (``Application.forge``): one ``ForgeService``
(created on first use, sharing the git runner's command log so "Git: Show Git Commands"
lists gh / glab calls too) and one :class:`ForgeState` per git repository.

A state opens its ``ForgeRepo`` lazily (provider detection, CLI + login check) and keeps
the **current branch's** pull / merge request with its review threads, the viewer's
pending review and the changed paths — what the status bar and the editor show. Windows
listen (:attr:`ForgeHub.listeners`); every callback runs on the GUI thread.
"""

from __future__ import annotations

import concurrent.futures
import logging
import time
from collections.abc import Callable, Coroutine, Sequence
from typing import TYPE_CHECKING, Any

from untitled3000.core.async_bridge import run_async
from untitled3000.ui.forge import LazyModule

if TYPE_CHECKING:
    from untitled3000.services.forge import (
        ChangeRequest,
        ForgeRepo,
        ForgeService,
        ForgeSettings,
        PendingReview,
        ReviewThread,
    )
    from untitled3000.ui.app import Application
    from untitled3000.ui.forge import model
    from untitled3000.ui.forge.inbox import InboxController
    from untitled3000.ui.forge.model import ForgeStatus, Problem
    from untitled3000.ui.git.hub import RepoState

else:
    model = LazyModule("untitled3000.ui.forge.model")

log = logging.getLogger(__name__)

Listener = Callable[["ForgeState"], None]


class ForgeState:
    """Code review state of one git repository (worktree)."""

    def __init__(self, hub: ForgeHub, git_state: RepoState) -> None:
        self.hub = hub
        self.git_state = git_state
        self.key = git_state.key
        self.repo: ForgeRepo | None = None
        self.status: ForgeStatus = "idle"
        self.problem: Problem | None = None  # why it is not "ok"
        self.error = ""  # the last refresh failed (data below is older)
        self.current: ChangeRequest | None = None  # the checked-out branch's PR / MR
        self.threads: list[ReviewThread] = []  # of ``current``
        self.pending: PendingReview | None = None  # the viewer's pending review on it
        self.files: frozenset[str] = frozenset()  # changed paths (new and old) of ``current``
        self.branch_key: tuple[str | None, str | None] | None = None  # (head, oid) loaded for
        self.version = 0  # grows when anything above changed
        self.busy: str | None = None
        self.loading = False
        self.last_load = 0.0  # time.monotonic() of the last finished load
        self._again = False

    def __repr__(self) -> str:
        return f"ForgeState({self.git_state.name!r}, {self.status}, v{self.version})"

    @property
    def kind(self) -> str | None:
        return self.repo.kind if self.repo is not None else None

    @property
    def noun(self) -> str:
        return model.noun(self.kind)

    @property
    def ok(self) -> bool:
        return self.status == "ok" and self.repo is not None

    def git_branch_key(self) -> tuple[str | None, str | None] | None:
        status = self.git_state.status
        if status is None:
            return None
        return status.branch.head, status.branch.oid


class ForgeHub:
    def __init__(self, app: Application) -> None:
        self.app = app
        self.states: dict[str, ForgeState] = {}
        self.listeners: list[Listener] = []
        self._service: ForgeService | None = None
        self._inbox: InboxController | None = None
        # tests: the fake gh / glab (services/forge/fake.py) instead of the real CLIs
        self.gh_argv: Sequence[str] | None = None
        self.glab_argv: Sequence[str] | None = None
        self.closed = False

    # -- settings / service -----------------------------------------------------------------
    def settings(self) -> ForgeSettings:
        from untitled3000.services.forge import settings_from

        return settings_from(self.app.settings.get)

    def enabled(self) -> bool:
        return (
            not self.closed
            and bool(self.app.settings.get("forge.enabled", True))
            and self.app.git.enabled()
        )

    @property
    def service(self) -> ForgeService:
        if self._service is None:
            from untitled3000.services.forge import ForgeService

            self._service = ForgeService(
                self.settings(),
                log=self.app.git.runner.log,
                gh_argv=self.gh_argv,
                glab_argv=self.glab_argv,
                on_notice=lambda msg: self.app.dispatcher.post(lambda: self.app.show_error(msg)),
            )
            self._apply_trust(self._service)
        return self._service

    def _apply_trust(self, service: ForgeService) -> None:
        """gh / glab in a folder that is not trusted: the git they start gets the safe
        overrides (``services/forge/runner.py``); the configuration comes from the git
        runner's listing."""
        git = self.app.git
        if getattr(getattr(self.app, "trust", None), "store", None) is None:
            return  # tests' stand-ins: everything trusted

        async def config_of(cwd: str) -> Any:
            return await git.runner.config_of(cwd)

        for cli in (service.gh, service.glab):
            cli.set_trust(git.trusted_root, config_of)

    def trust_changed(self) -> None:
        """A folder was trusted or no longer is (nothing cached here depends on it; the
        git runner forgets its configuration listings in ``RepoHub.trust_changed``)."""

    @property
    def inbox(self) -> InboxController:
        """Review requests waiting for me, across repositories (``ui/forge/inbox.py``)."""
        if self._inbox is None:
            from untitled3000.ui.forge.inbox import InboxController

            self._inbox = InboxController(self)
        return self._inbox

    def use_cli(
        self, *, gh_argv: Sequence[str] | None = None, glab_argv: Sequence[str] | None = None
    ) -> None:
        """Replace the CLIs (tests: the fakes); forgets every opened repository."""
        self.gh_argv, self.glab_argv = gh_argv, glab_argv
        self._service = None
        if self._inbox is not None:
            self._inbox.service_reset()
        for fs in self.states.values():
            self._reset(fs)

    def _reset(self, fs: ForgeState) -> None:
        fs.repo = None
        fs.status = "idle"
        fs.problem = None
        fs.current = None
        fs.threads = []
        fs.pending = None
        fs.files = frozenset()
        fs.branch_key = None
        fs.version += 1

    def settings_changed(self, keys: set[str] | frozenset[str]) -> None:
        if not any(k == "forge" or k.startswith("forge.") for k in keys):
            return
        if self._service is not None:
            self._service.update_settings(self.settings())
        if self._inbox is not None:
            self._inbox.settings_changed()
        for fs in self.states.values():
            if fs.status != "ok" or not self.enabled():
                self._reset(fs)
                self._notify(fs)

    # -- states -----------------------------------------------------------------------------
    def state_for(self, git_state: RepoState) -> ForgeState:
        fs = self.states.get(git_state.key)
        if fs is None or fs.git_state is not git_state:
            fs = ForgeState(self, git_state)
            self.states[git_state.key] = fs
        return fs

    def _notify(self, fs: ForgeState) -> None:
        for cb in list(self.listeners):
            try:
                cb(fs)
            except Exception:
                log.exception("forge listener failed")

    def notify(self, fs: ForgeState) -> None:
        self._notify(fs)

    # -- loading ----------------------------------------------------------------------------
    def load(self, fs: ForgeState, *, on_done: Callable[[ForgeState], None] | None = None) -> None:
        """Open the repository if needed, then (re)load the current branch's change request,
        its threads, the pending review and the changed paths — in the background."""
        if self.closed:
            return
        if not self.enabled():
            if fs.status != "disabled":
                self._reset(fs)
                fs.status = "disabled"
                fs.problem = model.Problem("disabled", "Code review is turned off (forge.enabled).")
                self._notify(fs)
            return
        if fs.loading:
            fs._again = True
            return
        fs.loading = True
        if fs.status == "idle":
            fs.status = "opening"
            self._notify(fs)
        service = self.service
        git_repo = fs.git_state.repo
        key = fs.git_branch_key()
        repo0 = fs.repo

        async def work() -> tuple[Any, ...]:
            repo = repo0
            if repo is None:
                from untitled3000.services.forge import ForgeNotLoggedIn

                repo = await service.open(git_repo, check_auth=False)
                auth = await repo.auth_status()  # not cached: a new login is noticed
                if not auth.logged_in:
                    raise ForgeNotLoggedIn(repo.cli.tool, repo.host, auth.detail)
            cr = await repo.current()
            threads: list[ReviewThread] = []
            pending = None
            files: set[str] = set()
            if cr is not None:
                threads = await repo.threads(cr)
                if cr.is_open:
                    pending = await repo.pending_review(cr)
                for f in await repo.cached_files(cr):
                    files.add(f.path)
                    if f.old_path:
                        files.add(f.old_path)
            return repo, cr, threads, pending, frozenset(files)

        def done(result: tuple[Any, ...]) -> None:
            repo, cr, threads, pending, files = result
            fs.loading = False
            fs.last_load = time.monotonic()
            fs.repo = repo
            fs.status = "ok"
            fs.problem = None
            fs.error = ""
            fs.branch_key = key
            changed = (cr, threads, pending, files) != (
                fs.current,
                fs.threads,
                fs.pending,
                fs.files,
            )
            fs.current, fs.threads, fs.pending, fs.files = cr, threads, pending, files
            if changed or repo0 is None:
                fs.version += 1
            self._notify(fs)
            if repo0 is None and self._inbox is not None:
                # e.g. logged in since the inbox found no host, or a repository inside a WSL
                # distribution whose glab the inbox has not looked for yet
                root = fs.git_state.repo.root if fs.git_state else None
                self._inbox.logged_in(str(root) if root is not None else None)
            if on_done is not None:
                on_done(fs)
            self._again_check(fs)

        def failed(exc: BaseException) -> None:
            fs.loading = False
            fs.last_load = time.monotonic()
            fs.branch_key = key
            problem = model.classify_error(exc)
            if fs.repo is None or problem.status == "not_logged_in":
                fs.repo = None
                fs.status = problem.status
                fs.problem = problem
                fs.current, fs.threads, fs.pending, fs.files = None, [], None, frozenset()
                fs.version += 1
            else:
                fs.error = problem.message  # keep what we had; say it is stale
            log.info("forge load failed: %s", exc)
            self._notify(fs)
            self._again_check(fs)

        run_async(self.app.runtime, self.app.dispatcher, work(), on_done=done, on_error=failed)

    def _again_check(self, fs: ForgeState) -> None:
        if fs._again:
            fs._again = False
            self.load(fs)

    # -- operations -------------------------------------------------------------------------
    def run[T](
        self,
        fs: ForgeState,
        coro: Coroutine[Any, Any, T],
        *,
        label: str = "",
        on_done: Callable[[T], None] | None = None,
        on_error: Callable[[BaseException], None] | None = None,
        reload: bool = True,
    ) -> concurrent.futures.Future[T] | None:
        """Run a forge operation (``label`` shown meanwhile); afterwards reload the current
        branch's change request (``reload=False`` for reads). Errors: ``on_error``, else
        :meth:`report`."""
        if self.closed:
            coro.close()
            return None

        def finish() -> None:
            if label:
                fs.busy = None
                self._notify(fs)
            if reload:
                self.load(fs)

        def done(result: T) -> None:
            finish()
            if on_done is not None:
                on_done(result)

        def failed(exc: BaseException) -> None:
            finish()
            (on_error or (lambda e: self.report(fs, e)))(exc)

        if label:
            fs.busy = label
            self._notify(fs)
        return run_async(self.app.runtime, self.app.dispatcher, coro, on_done=done, on_error=failed)

    def report(self, fs: ForgeState | None, exc: BaseException) -> None:
        """Show a failed operation readably (status bar; the hint in the message)."""
        problem = model.classify_error(exc)
        text = problem.message
        if problem.hint:
            text += f" — {problem.hint}"
        what = fs.noun if fs is not None else "code review"
        self.app.show_error(f"{what[:1].upper() + what[1:]}: {text}")
        if fs is not None and problem.status == "not_logged_in":
            self._reset(fs)
            fs.status = "not_logged_in"
            fs.problem = problem
            self._notify(fs)

    def shutdown(self) -> None:
        self.closed = True
        self.listeners.clear()
        if self._inbox is not None:
            self._inbox.shutdown()
