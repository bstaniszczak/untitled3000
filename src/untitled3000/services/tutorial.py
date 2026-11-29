"""The tutorial's sample project: a copy of ``docs/tutorial/bookshelf`` with a git history.

*Help: Create Tutorial Project…* copies the project (a small Django app, shipped with the
documentation) into a folder the user picks and gives it a short git history with a fixed
author and fixed dates, so the editor shows what the tutorial (``docs/user/tutorial.md``)
and its screenshots show — ``tools/gen_screenshots.py`` makes its copy with the same
function. Git runs through the app's :class:`GitRunner` (``git.path``, the bundled MinGit,
git inside WSL for a folder there); without git the files are copied anyway and the result
says why there is no history.
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path

from untitled3000.core.paths import docs_dir
from untitled3000.services.git import GitRunner
from untitled3000.services.git.errors import GitException

PROJECT_NAME = "bookshelf"
AUTHOR = ("Tutorial Author", "tutorial@example.com")


@dataclass(frozen=True, slots=True)
class Commit:
    date: str  # ISO 8601 with the offset: the author and committer date
    message: str
    paths: tuple[str, ...]  # files or folders, relative to the project


#: the project's history, oldest first; together the commits cover every file
HISTORY: tuple[Commit, ...] = (
    Commit(
        "2026-10-05T10:00:00+02:00",
        "Start the Bookshelf project",
        (".gitignore", "README.md", "manage.py", "pyproject.toml", "requirements.txt", "config"),
    ),
    Commit(
        "2026-10-12T15:30:00+02:00",
        "List the books with their prices",
        ("books", "tests"),
    ),
    Commit(
        "2026-10-19T09:15:00+02:00",
        "Run the app in docker compose",
        (".dockerignore", "Dockerfile", "compose.yaml"),
    ),
)

#: never copied (left behind when someone ran the sample in the docs folder)
SKIP = ("__pycache__", ".venv", "venv", "db.sqlite3", ".pytest_cache", ".ruff_cache", "uv.lock")


@dataclass(frozen=True, slots=True)
class Created:
    root: Path  # the new project folder
    git_error: str | None = None  # why it has no git history (None: it has one)


def source_dir() -> Path:
    """The sample project shipped with the documentation."""
    return docs_dir() / "tutorial" / PROJECT_NAME


def free_folder(parent: Path) -> Path:
    """``parent/bookshelf``, or ``bookshelf-2``, ``-3`` … when that name is taken."""
    candidate = parent / PROJECT_NAME
    n = 2
    while candidate.exists():
        candidate = parent / f"{PROJECT_NAME}-{n}"
        n += 1
    return candidate


def copy_project(source: Path, target: Path) -> None:
    """Copy the sample's files unchanged (bytes, line endings) into the new ``target``."""
    shutil.copytree(source, target, ignore=shutil.ignore_patterns(*SKIP))


async def make_history(runner: GitRunner, root: Path) -> None:
    """``git init`` in ``root`` and the commits of :data:`HISTORY` (fixed author and dates;
    no hooks, no signing, line endings kept). Raises :class:`GitException`."""
    name, email = AUTHOR
    own = ("-c", "core.autocrlf=false", "-c", "commit.gpgsign=false")
    await runner.run(["init", "-q", "-b", "main"], cwd=root, write=True)
    for commit in HISTORY:
        env = {
            "GIT_AUTHOR_NAME": name,
            "GIT_AUTHOR_EMAIL": email,
            "GIT_COMMITTER_NAME": name,
            "GIT_COMMITTER_EMAIL": email,
            "GIT_AUTHOR_DATE": commit.date,
            "GIT_COMMITTER_DATE": commit.date,
        }
        await runner.run([*own, "add", "--", *commit.paths], cwd=root, write=True)
        await runner.run(
            [*own, "commit", "-q", "--no-verify", "-m", commit.message],
            cwd=root,
            write=True,
            env=env,
        )


async def create_tutorial_project(
    parent: Path, runner: GitRunner | None, *, source: Path | None = None
) -> Created:
    """Copy the sample into a free folder under ``parent`` and give it its history (blocking
    file work runs in the loop's executor). ``runner=None``: no git, just the files."""
    import asyncio

    loop = asyncio.get_running_loop()
    src = source or source_dir()
    target = await loop.run_in_executor(None, free_folder, parent)
    await loop.run_in_executor(None, copy_project, src, target)
    if runner is None:
        return Created(target, "git is turned off (git.enabled)")
    try:
        await make_history(runner, target)
    except GitException as e:
        return Created(target, str(e))
    return Created(target)
