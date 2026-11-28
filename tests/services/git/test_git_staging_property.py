"""Property test: random edits, random hunk / line (un)staging and discarding, checked
against a pure-Python model and against git's own diffs."""

from __future__ import annotations

import random
from pathlib import Path

import pytest
from git_helpers import commit_all, py_apply, run, write

from untitled3000.core.gitdiff import FileDiff, build_patch
from untitled3000.services.git import GitRepo, GitRunner

VOCAB = [
    b"alpha",
    b"beta",
    b"",
    b"}",
    b"    return x",
    b"gamma\r",
    b"za\xc5\xbc\xc3\xb3\xc5\x82\xc4\x87",
]


def random_text(rnd: random.Random, n: int) -> bytes:
    lines = [rnd.choice([*VOCAB, b"uniq %d" % rnd.randrange(10_000)]) for _ in range(n)]
    text = b"\n".join(lines)
    return text + b"\n" if rnd.random() < 0.8 and lines else text


def mutate(rnd: random.Random, text: bytes) -> bytes:
    lines = text.split(b"\n")
    final = text.endswith(b"\n")
    if final:
        lines.pop()
    for _ in range(rnd.randrange(1, 8)):
        op = rnd.randrange(3)
        k = rnd.randrange(len(lines) + 1)
        if op == 0 or not lines:
            lines.insert(k, b"new %d" % rnd.randrange(1000))
        elif op == 1:
            del lines[min(k, len(lines) - 1)]
        else:
            lines[min(k, len(lines) - 1)] = b"changed %d" % rnd.randrange(1000)
    if rnd.random() < 0.2:
        final = not final
    out = b"\n".join(lines)
    return out + b"\n" if final and lines else out


def random_selection(rnd: random.Random, fd: FileDiff) -> dict[int, frozenset[int] | None]:
    sel: dict[int, frozenset[int] | None] = {}
    for k, h in enumerate(fd.hunks):
        r = rnd.random()
        if r < 0.3:
            continue
        if r < 0.55:
            sel[k] = None
        else:
            changes = h.change_indices()
            sel[k] = frozenset(i for i in changes if rnd.random() < 0.5)
    return sel or {0: None}


async def index_bytes(repo: GitRepo, path: str) -> bytes | None:
    return await repo.show("", path)


@pytest.mark.parametrize("seed", range(8))
def test_random_partial_staging(seed: int, make_repo, runner: GitRunner) -> None:
    rnd = random.Random(seed)
    root: Path = make_repo(f"prop{seed}")
    path = "file ż.txt"
    head = random_text(rnd, rnd.randrange(0, 25))
    write(root / path, head)
    commit_all(root, "base")
    work = mutate(rnd, head)
    write(root / path, work)
    repo = GitRepo(runner, root, root / ".git", root / ".git")

    async def scenario() -> None:
        for _step in range(4):
            index = await index_bytes(repo, path)
            assert index is not None
            action = rnd.choice(["stage", "stage", "unstage", "discard"])
            staged = action == "unstage"
            diffs = await repo.diff(path, staged=staged)
            if not diffs:
                continue
            (fd,) = diffs
            sel = random_selection(rnd, fd)
            reverse = action != "stage"
            patch = build_patch(fd, sel, reverse=reverse)
            if patch is None:
                continue
            target = index if action != "discard" else (root / path).read_bytes()
            expected = py_apply(target, patch)
            await repo.apply(patch, cached=action != "discard")
            if action == "discard":
                assert (root / path).read_bytes() == expected
            else:
                assert await index_bytes(repo, path) == expected
            # git's own diffs reassemble the change: HEAD --staged--> index --unstaged--> work
            index = await index_bytes(repo, path)
            assert index is not None
            cur_work = (root / path).read_bytes()
            staged_diff = await repo.diff(path, staged=True)
            unstaged_diff = await repo.diff(path)
            mid = head
            if staged_diff:
                p = build_patch(staged_diff[0])
                assert p is not None
                mid = py_apply(head, p)
            assert mid == index
            end = index
            if unstaged_diff:
                p = build_patch(unstaged_diff[0])
                assert p is not None
                end = py_apply(index, p)
            assert end == cur_work
        # stage all remaining hunks → index == worktree; unstage all → index == HEAD
        for fd in await repo.diff(path):
            for k in reversed(range(len(fd.hunks))):
                (fresh,) = await repo.diff(path)
                await repo.stage_hunk(fresh, min(k, len(fresh.hunks) - 1))
        assert await index_bytes(repo, path) == (root / path).read_bytes()
        while diffs := await repo.diff(path, staged=True):
            await repo.unstage_hunk(diffs[0], 0)
        assert await index_bytes(repo, path) == head

    run(scenario())
