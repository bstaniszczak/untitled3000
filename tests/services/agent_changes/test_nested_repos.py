"""Repositories nested inside a project (services/agent_changes/repos.py and the store's git
facts per repository): the bounded search (walk, ``find`` in a WSL distribution through a fake
runner), and checkpoints of a project folder that is no repository but holds several, or a
repository holding others — each file's pre-image comes from the innermost repository."""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest
from tests.services.agent_changes.test_agent_changes_service import Env, by_path, run
from tests.services.git.git_helpers import commit_all, init_repo, write

from untitled3000.core import agent_changes as ac
from untitled3000.core.paths import normalize_path
from untitled3000.core.wsl import RUN_SCRIPT
from untitled3000.services.agent_changes import repos
from untitled3000.services.agent_changes.repos import RepoScan
from untitled3000.services.agent_changes.scan import FindRun

WSL_ROOT = r"\\wsl.localhost\Ubuntu-22.04\home\me\projects\crates"


@pytest.fixture
def proj(tmp_path: Path) -> Path:
    p = normalize_path(tmp_path / "proj")
    p.mkdir()
    return p


# ------------------------------------------------------------------ the walk


def test_walk_finds_folders_and_files_named_dot_git(tmp_path: Path) -> None:
    root = tmp_path / "p"
    (root / ".git").mkdir(parents=True)  # the project's own: not nested
    (root / "parcels" / ".git" / "objects").mkdir(parents=True)
    write(root / "sub" / "mod" / ".git", "gitdir: ../../.git/modules/mod\n")  # a submodule
    (root / "a" / "b" / "c" / ".git").mkdir(parents=True)  # depth 3: found
    (root / "a" / "b" / "c" / "d" / ".git").mkdir(parents=True)  # depth 4: too deep
    # installed dependencies: pruned whatever history.exclude says
    (root / "node_modules" / "x" / ".git").mkdir(parents=True)
    (root / "web" / "node_modules" / "pkg" / ".git").mkdir(parents=True)
    (root / ".venv" / "src" / "lib" / ".git").mkdir(parents=True)
    (root / "skip" / "y" / ".git").mkdir(parents=True)  # history.exclude name
    (root / ".untitled" / "local" / "z" / ".git").mkdir(parents=True)
    got = repos.walk_repos(str(root), dirs=["skip"])
    want = [root / "a" / "b" / "c", root / "parcels", root / "sub" / "mod"]
    assert got == RepoScan(tuple(sorted(str(p) for p in want)), True, "walk")


def test_walk_is_bounded(tmp_path: Path) -> None:
    root = tmp_path / "p"
    for i in range(5):
        (root / f"r{i}" / ".git").mkdir(parents=True)
    got = repos.walk_repos(str(root), max_repos=3)
    assert len(got.roots) == 3 and not got.complete
    assert not repos.walk_repos(str(root), max_entries=2).complete
    ticks = iter(range(100))
    assert not repos.walk_repos(str(root), budget_s=1, clock=lambda: next(ticks)).complete
    assert repos.walk_repos(str(tmp_path / "missing")) == RepoScan((), True, "walk")


def test_walk_does_not_follow_links(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    (outside / "r" / ".git").mkdir(parents=True)
    root = tmp_path / "p"
    root.mkdir()
    try:
        os.symlink(outside, root / "link", target_is_directory=True)
    except OSError:
        pytest.skip("no symlinks here")
    assert repos.walk_repos(str(root)).roots == ()


# ------------------------------------------------------------------ find in WSL


class FakeRun:
    """Stands in for ``wsl.exe``: records the argv, answers with canned output."""

    def __init__(self, out: bytes, rc: int | None = 0, *, stderr: bytes = b"", cut: str = ""):
        self.out, self.rc, self.stderr, self.cut = out, rc, stderr, cut
        self.argv: list[str] = []

    async def __call__(
        self, argv: Sequence[str], env: Mapping[str, str], timeout: float, max_bytes: int
    ) -> FindRun:
        self.argv = list(argv)
        assert env.get("WSL_UTF8") == "1" and timeout > 0 and max_bytes > 0
        return FindRun(self.rc, self.out, self.stderr, self.cut)


def _nested(run: FakeRun, root: str = WSL_ROOT) -> RepoScan:
    return asyncio.run(
        repos.nested_repos(root, ["node_modules"], wsl_exe=lambda: "wsl.exe", run=run)
    )


def test_find_in_the_distribution_with_argv_only() -> None:
    run = FakeRun(b".\0./parcels\0./util\0./exports\0./warehouse\0")
    got = _nested(run)
    assert got == RepoScan(
        tuple(rf"{WSL_ROOT}\{n}" for n in ("exports", "parcels", "util", "warehouse")),
        True,
        "wsl",
    )
    argv = run.argv
    assert argv[:5] == ["wsl.exe", "-d", "Ubuntu-22.04", "--cd", "/"]
    i = argv.index(RUN_SCRIPT)
    # the project's path is only the cd argument; find gets the constant arguments
    assert argv[i + 2 : i + 4] == ["/home/me/projects/crates", "find"]
    assert "node_modules" in argv and "-maxdepth" in argv and "sh" in argv
    assert not any("crates" in a for a in argv[i + 3 :])


def test_find_that_cannot_run_falls_back_to_the_walk() -> None:
    # a find error (not "permission denied"): the walk of the share (unreachable here)
    got = _nested(FakeRun(b"", 2, stderr=b"find: unknown predicate"))
    assert got.how == "walk" and got.roots == ()
    # exit 1 for an unreadable folder only: the output counts
    got = _nested(FakeRun(b"./a\0", 1, stderr=b"find: './x': Permission denied\n"))
    assert got.how == "wsl" and got.roots == (rf"{WSL_ROOT}\a",)
    # cut short (time-out): what came counts, but the list may be incomplete
    got = _nested(FakeRun(b"./a\0./b", None, cut="no answer in 6 s"))
    assert got == RepoScan((rf"{WSL_ROOT}\a",), False, "wsl")


# ------------------------------------------------------------------ the store


def _crates(proj: Path) -> dict[str, Path]:
    """A project folder that is no repository, holding two repositories."""
    par = init_repo(proj / "parcels")
    write(par / "a.txt", "A\n")
    write(par / "dirty.txt", "D1\n")
    commit_all(par, "parcels")
    write(par / "dirty.txt", "D2\n")  # uncommitted at the checkpoint
    user = init_repo(proj / "util")
    write(user / "b.txt", "B\n")
    commit_all(user, "util")
    write(proj / "notes.txt", "N\n")  # in no repository
    return {"par": par, "util": user}


def test_a_project_of_nested_repositories(tmp_path: Path, proj: Path, git_env: None) -> None:
    r = _crates(proj)
    par, user = r["par"], r["util"]
    e = Env(tmp_path, proj, git=True)

    async def go() -> None:
        cp = await e.svc.new_checkpoint(proj, origin="prompt")
        write(par / "a.txt", "A2\n")
        write(par / "new.txt", "NEW\n")
        write(par / "dirty.txt", "D3\n")
        (user / "b.txt").unlink()
        write(proj / "notes.txt", "N2\n")
        e.svc.note_changed(
            proj,
            par / "a.txt",
            par / "new.txt",
            par / "dirty.txt",
            user / "b.txt",
            proj / "notes.txt",
        )
        ch = by_path(await e.svc.changes(cp))
        assert {n: c.kind for n, c in ch.items()} == {
            "a.txt": "modified",
            "new.txt": "added",
            "dirty.txt": "modified",
            "b.txt": "deleted",
            "notes.txt": "modified",
        }
        assert ch["a.txt"].pre_image.kind == "git_blob" and ch["a.txt"].revertible
        assert await e.svc.pre_image_bytes(ch["a.txt"]) == b"A\n"
        assert (
            ch["new.txt"].pre_image.kind == "git_blob" and ch["new.txt"].pre_image.exists is False
        )
        assert await e.svc.pre_image_bytes(ch["b.txt"]) == b"B\n"
        assert ch["dirty.txt"].pre_image.kind == "disk"  # git listed it: captured
        assert await e.svc.pre_image_bytes(ch["dirty.txt"]) == b"D2\n"
        assert not ch["notes.txt"].pre_image.known  # no repository vouches for it
        plan = await e.svc.revert_plan(ch["new.txt"], b"NEW\n")
        assert plan.action == "delete"
        plan = await e.svc.revert_plan(ch["b.txt"], None)
        assert plan.action == "write" and plan.data == b"B\n"
        await e.svc.flush()
        return None

    run(go())
    doc = json.loads(next(e.project_dir.glob("cp-*.json")).read_text(encoding="utf-8"))
    assert doc["git"] is None and doc["version"] == 1
    nested = {Path(g["repo_root"]).name: g for g in doc["nested_git"]}
    assert set(nested) == {"parcels", "util"}
    assert nested["parcels"]["complete"] and nested["parcels"]["dirty"] == ["dirty.txt"]

    # after a restart the facts come from the file; the repositories are found again
    e.restart()

    async def again() -> None:
        (cp,) = await e.svc.checkpoints(proj)
        ch = by_path(await e.svc.changes(cp))
        assert await e.svc.pre_image_bytes(ch["a.txt"]) == b"A\n"
        assert ch["new.txt"].kind == "added"

    run(again())


def test_a_repository_nested_in_the_project_s_repository(
    tmp_path: Path, proj: Path, git_env: None
) -> None:
    init_repo(proj)
    write(proj / ".gitignore", "lib/\n")
    write(proj / "top.txt", "T\n")
    commit_all(proj, "outer")
    lib = init_repo(proj / "lib")
    write(lib / "x.c", "X\n")
    commit_all(lib, "lib")
    e = Env(tmp_path, proj, git=True)

    async def go() -> None:
        cp = await e.svc.new_checkpoint(proj)
        write(lib / "x.c", "X2\n")
        write(proj / "top.txt", "T2\n")
        e.svc.note_changed(proj, lib / "x.c", proj / "top.txt")
        ch = by_path(await e.svc.changes(cp))
        # the outer repository lists lib/ as ignored: without lib's facts this was unknown
        assert ch["x.c"].pre_image.kind == "git_blob"
        assert await e.svc.pre_image_bytes(ch["x.c"]) == b"X\n"
        assert await e.svc.pre_image_bytes(ch["top.txt"]) == b"T\n"

    run(go())


def test_a_nested_repository_without_status_vouches_for_nothing(
    tmp_path: Path, proj: Path, git_env: None
) -> None:
    init_repo(proj)
    write(proj / "plain" / "p.txt", "P\n")  # tracked by the outer repository
    commit_all(proj, "outer")
    lib = init_repo(proj / "lib")
    write(lib / "x.c", "X\n")
    commit_all(lib, "lib")

    async def found(_root: str, _patterns: Any) -> RepoScan:
        # "plain" is no repository (as if its status had failed): never the outer facts
        return RepoScan((str(proj / "plain"), str(lib)), True, "walk")

    e = Env(tmp_path, proj, git=True, find_repos=found)

    async def go() -> None:
        cp = await e.svc.new_checkpoint(proj)
        write(proj / "plain" / "p.txt", "P2\n")
        write(lib / "x.c", "X2\n")
        e.svc.note_changed(proj, proj / "plain" / "p.txt", lib / "x.c")
        ch = by_path(await e.svc.changes(cp))
        assert not ch["p.txt"].pre_image.known
        assert ch["x.c"].pre_image.kind == "git_blob"  # the other repository keeps its facts
        await e.svc.flush()

    run(go())
    doc = json.loads(next(e.project_dir.glob("cp-*.json")).read_text(encoding="utf-8"))
    nested = {Path(g["repo_root"]).name: g for g in doc["nested_git"]}
    assert nested["plain"] == {
        "repo_root": nested["plain"]["repo_root"],
        "head": None,
        "dirty": [],
        "complete": False,
    }
    assert nested["lib"]["complete"]


def test_the_search_is_reused_for_a_while(tmp_path: Path, proj: Path, git_env: None) -> None:
    from untitled3000.services.agent_changes import service as svc_mod

    calls: list[str] = []
    now = [1000.0]

    async def found(root: str, _patterns: Any) -> RepoScan:
        calls.append(root)
        return RepoScan((), True, "walk")

    e = Env(tmp_path, proj, git=True, find_repos=found, monotonic=lambda: now[0])

    async def go() -> None:
        await e.svc.new_checkpoint(proj)
        now[0] += svc_mod.NESTED_TTL_S - 1
        await e.svc.new_checkpoint(proj)
        assert len(calls) == 1
        now[0] += 1
        await e.svc.new_checkpoint(proj)
        assert len(calls) == 2

    run(go())


def test_no_git_runner_no_search(tmp_path: Path, proj: Path) -> None:
    async def found(_root: str, _patterns: Any) -> RepoScan:
        raise AssertionError("not searched without git")

    e = Env(tmp_path, proj, find_repos=found)
    run(e.svc.new_checkpoint(proj))


def test_a_search_that_hangs_costs_the_checkpoint_nothing(
    tmp_path: Path, proj: Path, monkeypatch: pytest.MonkeyPatch, git_env: None
) -> None:
    from untitled3000.services.agent_changes import service as svc_mod

    monkeypatch.setattr(svc_mod, "NESTED_BUDGET_S", 0.2)

    async def hangs(_root: str, _patterns: Any) -> RepoScan:
        await asyncio.sleep(30)
        return RepoScan()

    init_repo(proj)
    write(proj / "a.txt", "A\n")
    commit_all(proj, "first")
    e = Env(tmp_path, proj, git=True, find_repos=hangs)

    async def go() -> None:
        cp = await asyncio.wait_for(e.svc.new_checkpoint(proj), 10)
        write(proj / "a.txt", "A2\n")
        e.svc.note_changed(proj, proj / "a.txt")
        (c,) = await e.svc.changes(cp)
        assert c.pre_image.kind == "git_blob"  # the project's own facts are there

    run(go())


def test_nested_facts_in_a_checkpoint_file_must_lie_in_the_project(proj: Path) -> None:
    data = ac.CheckpointData(
        ac.Checkpoint(
            ac.new_checkpoint_id(1_764_800_000_000, "0" * 12), 1_764_800_000_000, str(proj)
        ),
        nested=(ac.GitFacts(str(proj / "parcels"), "a" * 40),),
    )
    doc = ac.to_doc(data)
    assert ac.from_doc(doc, str(proj)) is not None
    doc["nested_git"][0]["repo_root"] = str(proj.parent / "elsewhere")
    assert ac.from_doc(doc, str(proj)) is None


def test_a_slow_project_status_does_not_cost_the_nested_facts(
    tmp_path: Path, proj: Path, monkeypatch: pytest.MonkeyPatch, git_env: None
) -> None:
    from untitled3000.services.agent_changes import service as svc_mod

    init_repo(proj)
    write(proj / ".gitignore", "lib/\n")
    commit_all(proj, "outer")
    lib = init_repo(proj / "lib")
    write(lib / "x.c", "X\n")
    commit_all(lib, "lib")
    monkeypatch.setattr(svc_mod, "NESTED_BUDGET_S", 3.0)
    real = svc_mod.AgentChanges._status  # pyright: ignore[reportPrivateUsage]

    async def slow(self: svc_mod.AgentChanges, repo: Any) -> Any:
        if Path(repo.root).name == proj.name:
            await asyncio.sleep(4.0)  # the project's status: slower than the nested budget
        return await real(self, repo)

    monkeypatch.setattr(svc_mod.AgentChanges, "_status", slow)
    e = Env(tmp_path, proj, git=True)

    async def go() -> None:
        await e.svc.new_checkpoint(proj)
        await e.svc.flush()

    run(go())
    doc = json.loads(next(e.project_dir.glob("cp-*.json")).read_text(encoding="utf-8"))
    assert doc["git"]["complete"]
    (lib_facts,) = doc["nested_git"]
    assert lib_facts["complete"] and lib_facts["head"] is not None


def test_a_linked_worktree_of_the_project_s_repository_is_skipped(
    tmp_path: Path, proj: Path, git_env: None
) -> None:
    from tests.services.git.git_helpers import sh

    init_repo(proj)
    write(proj / ".gitignore", ".wt/\n")
    write(proj / "a.txt", "A\n")
    commit_all(proj, "outer")
    sh(proj, "worktree", "add", "-q", str(proj / ".wt" / "x"))
    other = init_repo(proj / "other")
    write(other / "o.txt", "O\n")
    commit_all(other, "other")
    e = Env(tmp_path, proj, git=True)

    async def go() -> None:
        cp = await e.svc.new_checkpoint(proj)
        write(proj / ".wt" / "x" / "a.txt", "A2\n")
        e.svc.note_changed(proj, proj / ".wt" / "x" / "a.txt")
        (c,) = await e.svc.changes(cp)
        assert not c.pre_image.known  # ignored by the project's repository: no facts
        await e.svc.flush()

    run(go())
    doc = json.loads(next(e.project_dir.glob("cp-*.json")).read_text(encoding="utf-8"))
    assert [Path(g["repo_root"]).name for g in doc["nested_git"]] == ["other"]


def test_a_failed_search_is_retried_soon_and_a_new_exclude_searches_again(
    tmp_path: Path, proj: Path, git_env: None
) -> None:
    from dataclasses import replace

    from untitled3000.services.agent_changes import service as svc_mod

    calls: list[tuple[str, ...]] = []
    now = [1000.0]
    complete = [False]

    async def found(_root: str, patterns: Any) -> RepoScan:
        calls.append(tuple(patterns))
        return RepoScan((), complete[0], "walk")

    e = Env(tmp_path, proj, git=True, find_repos=found, monotonic=lambda: now[0])

    async def go() -> None:
        await e.svc.new_checkpoint(proj)
        now[0] += svc_mod.NESTED_RETRY_S - 1
        await e.svc.new_checkpoint(proj)
        assert len(calls) == 1  # incomplete: reused only briefly
        now[0] += 1
        complete[0] = True
        await e.svc.new_checkpoint(proj)
        assert len(calls) == 2
        now[0] += svc_mod.NESTED_RETRY_S
        await e.svc.new_checkpoint(proj)
        assert len(calls) == 2  # complete: reused for NESTED_TTL_S
        e.limits = replace(e.limits, exclude=("build/",))
        await e.svc.new_checkpoint(proj)
        assert len(calls) == 3 and calls[-1] == ("build/",)

    run(go())


def test_a_git_pre_image_of_another_commit_is_not_read(
    tmp_path: Path, proj: Path, git_env: None
) -> None:
    from dataclasses import replace

    par = init_repo(proj / "parcels")
    write(par / "a.txt", "A\n")
    first = commit_all(par, "first")
    write(par / "b.txt", "B\n")  # a.txt is the same in both commits
    commit_all(par, "second")
    e = Env(tmp_path, proj, git=True)

    async def go() -> None:
        cp = await e.svc.new_checkpoint(proj)
        write(par / "a.txt", "A2\n")
        e.svc.note_changed(proj, par / "a.txt")
        (c,) = await e.svc.changes(cp)
        assert c.pre_image.where == "git" and c.pre_image.git_oid != first
        assert await e.svc.pre_image_bytes(c) == b"A\n"
        # the same bytes at another commit: not the facts' commit, never read
        other = replace(c, pre_image=replace(c.pre_image, git_oid=first))
        assert await e.svc.pre_image_bytes(other) is None
        assert (await e.svc.revert_plan(other, b"A2\n")).action == "none"

    run(go())


def test_sibling_repositories_with_a_common_prefix(
    tmp_path: Path, proj: Path, git_env: None
) -> None:
    par = init_repo(proj / "par")
    write(par / "a.txt", "PAR\n")
    commit_all(par, "par")
    parcels = init_repo(proj / "parcels")
    write(parcels / "a.txt", "PARCELS\n")
    commit_all(parcels, "parcels")
    e = Env(tmp_path, proj, git=True)

    async def go() -> None:
        cp = await e.svc.new_checkpoint(proj)
        write(par / "a.txt", "x\n")
        write(parcels / "a.txt", "y\n")
        write(parcels / "new.txt", "n\n")
        e.svc.note_changed(proj, par / "a.txt", parcels / "a.txt", parcels / "new.txt")
        ch = {
            Path(c.path).parent.name + "/" + Path(c.path).name: c for c in await e.svc.changes(cp)
        }
        assert await e.svc.pre_image_bytes(ch["par/a.txt"]) == b"PAR\n"
        assert await e.svc.pre_image_bytes(ch["parcels/a.txt"]) == b"PARCELS\n"
        assert ch["parcels/new.txt"].kind == "added"

    run(go())
