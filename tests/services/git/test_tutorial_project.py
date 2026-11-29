"""The tutorial's sample project (services/tutorial.py): copied unchanged, with its git
history (fixed author and dates), next to an existing copy, without git."""

from __future__ import annotations

from pathlib import Path

from git_helpers import run, sh

from untitled3000.services import tutorial
from untitled3000.services.git import GitRunner


def files_of(root: Path) -> dict[str, bytes]:
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file() and ".git" not in p.relative_to(root).parts
    }


def sample_files() -> dict[str, bytes]:
    src = tutorial.source_dir()
    return {
        rel: data
        for rel, data in files_of(src).items()
        if not any(part in tutorial.SKIP for part in Path(rel).parts)
    }


def test_the_history_covers_every_file() -> None:
    covered = [Path(p) for c in tutorial.HISTORY for p in c.paths]
    for rel in sample_files():
        assert any(Path(rel).is_relative_to(c) for c in covered), rel


def test_created_with_its_history(tmp_path: Path, runner: GitRunner) -> None:
    created = run(tutorial.create_tutorial_project(tmp_path, runner))
    root = created.root
    assert created.git_error is None
    assert root == tmp_path / "bookshelf"
    assert files_of(root) == sample_files()  # bytes and line endings unchanged
    log = sh(root, "log", "--format=%an <%ae>|%aI|%cI|%s").decode().splitlines()
    name, email = tutorial.AUTHOR
    assert log == [
        f"{name} <{email}>|{c.date}|{c.date}|{c.message}" for c in reversed(tutorial.HISTORY)
    ]
    assert sh(root, "status", "--porcelain").decode() == ""  # everything committed
    assert sh(root, "branch", "--show-current").decode().strip() == "main"


def test_a_second_copy_gets_a_free_name(tmp_path: Path, runner: GitRunner) -> None:
    (tmp_path / "bookshelf").mkdir()
    (tmp_path / "bookshelf-2").mkdir()
    created = run(tutorial.create_tutorial_project(tmp_path, runner))
    assert created.root == tmp_path / "bookshelf-3"
    assert (created.root / "manage.py").is_file()


def test_without_git_the_files_are_copied_anyway(tmp_path: Path) -> None:
    created = run(tutorial.create_tutorial_project(tmp_path, None))
    assert created.git_error and "git.enabled" in created.git_error
    assert files_of(created.root) == sample_files()
    assert not (created.root / ".git").exists()
    missing = GitRunner("definitely-not-git-u3k.exe")
    again = run(tutorial.create_tutorial_project(tmp_path, missing))
    assert again.root.name == "bookshelf-2" and again.git_error
    assert (again.root / "books" / "views.py").is_file()


def test_left_overs_are_not_copied(tmp_path: Path, runner: GitRunner) -> None:
    src = tmp_path / "src"
    (src / "pkg" / "__pycache__").mkdir(parents=True)
    (src / "pkg" / "__pycache__" / "m.cpython-312.pyc").write_bytes(b"\0")
    (src / ".venv").mkdir()
    (src / "db.sqlite3").write_bytes(b"")
    (src / "pkg" / "m.py").write_bytes(b"x = 1\r\n")
    created = run(tutorial.create_tutorial_project(tmp_path / "out", None, source=src))
    assert files_of(created.root) == {"pkg/m.py": b"x = 1\r\n"}
