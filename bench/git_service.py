"""Benchmark the git service on a synthetic repository in a temp dir.

Run: uv run python bench/git_service.py [--files N] [--lines N] [--commits N]

* process spawn cost (``git version`` through the runner);
* ``status`` on a repository with N files (default 10 000; cold = first call, warm =
  median of the next ones; with a few modified + untracked files);
* ``blame`` of an N-line file (default 5 000) with history (default 30 commits touching
  it), from HEAD and with ``--contents`` (unsaved buffer), whole and ±200 lines around a
  caret (``-L``, what the inline blame asks for);
* ``diff`` of that file with scattered edits, ``line_changes`` (gutter) on it.

The user's git config is kept out (``GIT_CONFIG_GLOBAL`` = empty file, no system config).
"""

from __future__ import annotations

import argparse
import asyncio
import os
import random
import statistics
import subprocess
import tempfile
import time
from collections.abc import Awaitable, Callable
from pathlib import Path

from untitled3000.core.line_changes import line_changes
from untitled3000.services.git import GitRepo, GitRunner

FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def sh(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, creationflags=FLAGS)


async def timed[T](fn: Callable[[], Awaitable[T]], n: int) -> tuple[float, float, T]:
    """(first call ms, median of the remaining n - 1 ms, last result)."""
    times: list[float] = []
    result: T | None = None
    for _ in range(n):
        t0 = time.perf_counter()
        result = await fn()
        times.append((time.perf_counter() - t0) * 1000)
    assert result is not None
    return times[0], statistics.median(times[1:] or times), result


def build_repo(root: Path, files: int, lines: int, commits: int) -> Path:
    sh(root, "init", "-q", "-b", "main")
    for k, v in (("user.name", "Bench"), ("user.email", "b@x"), ("core.autocrlf", "false")):
        sh(root, "config", k, v)
    for i in range(files):
        d = root / f"pkg{i % 100:02d}" / f"sub{i % 7}"
        d.mkdir(parents=True, exist_ok=True)
        (d / f"module_{i}.py").write_text(
            f"# file {i}\nVALUE = {i}\n", encoding="utf-8", newline="\n"
        )
    rnd = random.Random(3)
    big = root / "big.py"
    text = [f"line_{i} = compute({i}, {rnd.randrange(1000)})\n" for i in range(lines)]
    big.write_text("".join(text), encoding="utf-8", newline="\n")
    sh(root, "add", "-A")
    sh(root, "commit", "-q", "-m", "initial")
    for c in range(commits):
        for _ in range(lines // 50):
            k = rnd.randrange(lines)
            text[k] = f"line_{k} = changed_in_{c}({rnd.randrange(1000)})\n"
        big.write_text("".join(text), encoding="utf-8", newline="\n")
        sh(root, "commit", "-q", "-am", f"change {c}")
    return big


async def main_async(args: argparse.Namespace, root: Path) -> None:
    runner = GitRunner()
    first, med, _ = await timed(lambda: runner.run(["version"], cwd=root), 20)
    print(f"spawn (git version)        first {first:7.1f} ms   median {med:6.1f} ms")
    repo = await GitRepo.open(root, runner)
    big = root / "big.py"
    # a few changes for status
    for i in range(5):
        p = root / f"pkg{i:02d}" / "sub0" / f"module_{i}.py"
        if p.exists():
            p.write_text("changed\n", encoding="utf-8", newline="\n")
        (root / f"untracked_{i}.txt").write_text("u\n", encoding="utf-8", newline="\n")
    first, med, st = await timed(repo.status, 6)
    print(
        f"status ({args.files} files)     first {first:7.1f} ms   median {med:6.1f} ms"
        f"   ({len(st.entries)} entries)"
    )
    first, med, bl = await timed(lambda: repo.blame(big), 4)
    print(
        f"blame ({args.lines} lines)       first {first:7.1f} ms   median {med:6.1f} ms"
        f"   ({len({b.oid for b in bl})} commits)"
    )
    content = big.read_bytes()
    lines = content.decode().splitlines(keepends=True)
    rnd = random.Random(5)
    for _ in range(8):
        k = rnd.randrange(len(lines))
        lines[k] = "edited = True\n"
    lines.insert(10, "inserted = 1\n")
    edited = "".join(lines)
    first, med, bl = await timed(lambda: repo.blame(big, contents=edited.encode()), 4)
    unc = sum(1 for b in bl if b.uncommitted)
    print(
        f"blame --contents           first {first:7.1f} ms   median {med:6.1f} ms"
        f"   ({unc} uncommitted lines)"
    )
    caret = len(lines) // 2
    window = (max(0, caret - 200), min(len(lines) - 1, caret + 200))
    first, med, bl = await timed(lambda: repo.blame(big, contents=edited.encode(), lines=window), 4)
    print(
        f"blame --contents -L ±200   first {first:7.1f} ms   median {med:6.1f} ms"
        f"   ({len(bl)} lines; the inline blame after a typing pause)"
    )
    big.write_text(edited, encoding="utf-8", newline="\n")
    first, med, diffs = await timed(lambda: repo.diff(big), 5)
    print(
        f"diff (1 file, 9 edits)     first {first:7.1f} ms   median {med:6.1f} ms"
        f"   ({sum(len(d.hunks) for d in diffs)} hunks)"
    )
    base = (await repo.show("", big) or b"").decode()
    t0 = time.perf_counter()
    for _ in range(10):
        ch = line_changes(base, edited)
    print(
        f"line_changes ({args.lines} lines) {(time.perf_counter() - t0) * 100:13.1f} ms"
        f"   ({len(ch)} changes)"
    )


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--files", type=int, default=10_000)
    ap.add_argument("--lines", type=int, default=5_000)
    ap.add_argument("--commits", type=int, default=30)
    args = ap.parse_args()
    with tempfile.TemporaryDirectory(prefix="u3k-git-bench-") as tmp:
        empty = Path(tmp) / "empty-gitconfig"
        empty.write_text("")
        os.environ.update(
            GIT_CONFIG_GLOBAL=str(empty), GIT_CONFIG_NOSYSTEM="1", U3K_HOME=str(Path(tmp) / "home")
        )
        root = Path(tmp) / "repo"
        root.mkdir()
        t0 = time.perf_counter()
        build_repo(root, args.files, args.lines, args.commits)
        print(f"(setup {time.perf_counter() - t0:.1f} s)")
        asyncio.run(main_async(args, root))


if __name__ == "__main__":
    main()
