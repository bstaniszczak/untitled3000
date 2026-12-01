"""``ForgeService``: picks the provider of a repository and hands out :class:`ForgeRepo`\\ s.

One instance per app (like ``GitRunner``). It owns the two CLI runners (``gh``, ``glab``)
and their shared command log (pass the git runner's ``log`` to merge them into one "Show
Git Commands" list), and caches one :class:`ForgeRepo` per (worktree, remote).
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping, Sequence

from untitled3000.core.wsl import parse_wsl_mode
from untitled3000.services.forge.config import ForgeSettings
from untitled3000.services.forge.errors import ForgeDisabled, NoForgeRemote
from untitled3000.services.forge.github import GitHubRepo
from untitled3000.services.forge.gitlab import GitLabRepo
from untitled3000.services.forge.models import AuthStatus
from untitled3000.services.forge.provider import ForgeRepo
from untitled3000.services.forge.remotes import RepoRef, detect_repo, redact_url
from untitled3000.services.forge.runner import ForgeCli
from untitled3000.services.git.commandlog import CommandLog
from untitled3000.services.git.repo import GitRepo
from untitled3000.services.wsl import WslPrograms


class ForgeService:
    def __init__(
        self,
        settings: ForgeSettings | None = None,
        *,
        log: CommandLog | None = None,
        gh_argv: Sequence[str] | None = None,
        glab_argv: Sequence[str] | None = None,
        env: Mapping[str, str] | None = None,
        wsl_env: Mapping[str, str] | None = None,
        wsl: WslPrograms | None = None,
        on_notice: Callable[[str], None] | None = None,
    ) -> None:
        """``gh_argv`` / ``glab_argv`` replace the executables (tests: the fake CLI);
        ``env`` adds variables to every Windows CLI call, ``wsl_env`` to every call inside
        WSL; ``on_notice`` hears (on the loop thread) when a CLI inside WSL is unusable and
        the Windows one is used instead."""
        self.settings = settings or ForgeSettings()
        self.log = log if log is not None else CommandLog(200)
        s = self.settings
        common = {"log": self.log, "env": env, "wsl_env": wsl_env, "wsl": wsl}
        self.gh = ForgeCli(
            "gh",
            s.gh_path,
            argv=gh_argv,
            wsl_mode=parse_wsl_mode(s.gh_wsl_mode, "windows"),
            on_notice=on_notice,
            **common,
        )
        self.glab = ForgeCli(
            "glab",
            s.glab_path,
            argv=glab_argv,
            wsl_mode=parse_wsl_mode(s.glab_wsl_mode, "inside"),
            on_notice=on_notice,
            **common,
        )
        self._repos: dict[tuple[str, str, str], ForgeRepo] = {}

    def update_settings(self, settings: ForgeSettings) -> None:
        """Settings changed: new paths / hosts apply to the next :meth:`open`."""
        old = self.settings
        self.settings = settings
        if settings.gh_path != old.gh_path:
            self.gh.set_path(settings.gh_path)
        if settings.glab_path != old.glab_path:
            self.glab.set_path(settings.glab_path)
        self.gh.set_wsl_mode(parse_wsl_mode(settings.gh_wsl_mode, "windows"))
        self.glab.set_wsl_mode(parse_wsl_mode(settings.glab_wsl_mode, "inside"))
        if (settings.github_hosts, settings.gitlab_hosts) != (old.github_hosts, old.gitlab_hosts):
            self._repos.clear()
        for r in self._repos.values():
            r.list_limit = settings.list_limit

    def cli_for(self, ref: RepoRef) -> ForgeCli:
        return self.gh if ref.provider == "github" else self.glab

    async def detect(self, git: GitRepo, *, remote: str | None = None) -> RepoRef:
        """The code review repository of ``git``: ``remote`` if given, else the current
        branch's remote, else ``origin``, else the other remotes. Raises
        :class:`NoForgeRemote`."""
        remotes = await git.remotes()
        pairs = [(r.name, r.fetch_url or r.push_url) for r in remotes]
        preferred = remote or await _branch_remote(git)
        if remote is not None:
            pairs = [p for p in pairs if p[0] == remote]
        ref = detect_repo(
            pairs,
            preferred=preferred,
            github_hosts=self.settings.github_hosts,
            gitlab_hosts=self.settings.gitlab_hosts,
        )
        if ref is None:
            raise NoForgeRemote([f"{n} {redact_url(u)}" for n, u in pairs])
        return ref

    def repo_for(self, ref: RepoRef, git: GitRepo) -> ForgeRepo:
        """The (cached) :class:`ForgeRepo` for ``ref`` — no I/O."""
        key = (os.path.normcase(str(git.root)), ref.provider, f"{ref.host}/{ref.path}")
        repo = self._repos.get(key)
        if repo is None:
            cls = GitHubRepo if ref.provider == "github" else GitLabRepo
            cli = self.cli_for(ref).at(git.root)  # inside WSL for a WSL repository
            repo = cls(cli, ref, git, list_limit=self.settings.list_limit)
            self._repos[key] = repo
        return repo

    async def open(
        self, git: GitRepo, *, remote: str | None = None, check_auth: bool = True
    ) -> ForgeRepo:
        """Detect the provider and return its :class:`ForgeRepo`.

        Raises :class:`ForgeDisabled` (``forge.enabled = false``), :class:`NoForgeRemote`,
        :class:`ForgeToolNotFound` (``gh`` / ``glab`` missing, with an install hint) and —
        with ``check_auth`` — :class:`ForgeNotLoggedIn` (with a login hint).
        """
        if not self.settings.enabled:
            raise ForgeDisabled()
        ref = await self.detect(git, remote=remote)
        repo = self.repo_for(ref, git)
        await repo.cli.check_available()  # ForgeToolNotFound early, before any API call
        if check_auth:
            await repo.ensure_auth()
        return repo

    async def auth_status(self, ref: RepoRef) -> AuthStatus:
        return await self.cli_for(ref).auth_status(ref.host)


async def _branch_remote(git: GitRepo) -> str | None:
    out = await git.git("symbolic-ref", "--quiet", "--short", "HEAD", ok=(0, 1, 128))
    branch = out.text.strip()
    if out.returncode != 0 or not branch:
        return None
    cfg = await git.git("config", "--get", f"branch.{branch}.remote", ok=(0, 1))
    name = cfg.text.strip()
    return name if name and name != "." else None
