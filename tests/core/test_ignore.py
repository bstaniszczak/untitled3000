from __future__ import annotations

from pathlib import Path

import pytest

from untitled3000.core.ignore import (
    TREE_IGNORED_MODES,
    IgnoreRules,
    clean_excludes,
    find_git_dir,
    tree_ignored_mode,
    tree_visibility,
)


def write(root: Path, rel: str, text: str = "") -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(text.encode())
    return p


def test_builtins_ignored_at_any_depth(tmp_path: Path) -> None:
    r = IgnoreRules.for_root(tmp_path)
    assert r.is_ignored(".git", True)
    assert r.is_ignored(".git/config", False)
    assert r.is_ignored("src/__pycache__", True)
    assert r.is_ignored("src/__pycache__/a.cpython-312.pyc", False)
    assert r.is_ignored("a/.ruff_cache/x", False)
    assert not r.is_ignored("src/main.py", False)
    assert not r.is_ignored("src/git/main.py", False)
    assert not r.is_ignored("", True)


def test_project_excludes_gitignore_syntax(tmp_path: Path) -> None:
    r = IgnoreRules.for_root(tmp_path, ["node_modules", "*.min.js", "build/", "/out", " .venv "])
    assert r.is_ignored("node_modules", True)
    assert r.is_ignored("web/node_modules/react/index.js", False)
    assert r.is_ignored("static/app.min.js", False)
    assert not r.is_ignored("static/app.js", False)
    assert r.is_ignored("build", True)
    assert r.is_ignored("build/x.o", False)
    assert not r.is_ignored("build", False)  # "build/" only matches directories
    assert r.is_ignored("out", True)
    assert not r.is_ignored("src/out", True)  # anchored
    assert r.is_ignored(".venv/Lib/site.py", False)


def test_clean_excludes() -> None:
    assert clean_excludes([" a ", "", "# c", "!neg", "b\\c", "a"]) == ("a", "b/c")


def test_root_gitignore(tmp_path: Path) -> None:
    write(tmp_path, ".gitignore", "# comment\n*.log\n!keep.log\nbuild/\n/root_only.txt\n")
    r = IgnoreRules.for_root(tmp_path)
    assert r.is_ignored("x.log", False)
    assert r.is_ignored("deep/er/x.log", False)
    assert not r.is_ignored("keep.log", False)
    assert r.is_ignored("build", True)
    assert r.is_ignored("a/build/out.o", False)
    assert r.is_ignored("root_only.txt", False)
    assert not r.is_ignored("sub/root_only.txt", False)
    assert not r.is_ignored(".gitignore", False)


def test_nested_gitignore_relative_and_overrides(tmp_path: Path) -> None:
    write(tmp_path, ".gitignore", "*.tmp\ndata/\n")
    write(tmp_path, "pkg/.gitignore", "/local.txt\n!important.tmp\n")
    r = IgnoreRules.for_root(tmp_path)
    assert r.is_ignored("pkg/local.txt", False)
    assert not r.is_ignored("local.txt", False)
    assert not r.is_ignored("pkg/sub/local.txt", False)  # anchored to pkg/
    assert r.is_ignored("pkg/x.tmp", False)
    assert not r.is_ignored("pkg/important.tmp", False)  # deeper file re-includes
    assert r.is_ignored("important.tmp", False)


def test_cannot_reinclude_inside_ignored_dir(tmp_path: Path) -> None:
    write(tmp_path, ".gitignore", "logs/\n!logs/keep.txt\n")
    write(tmp_path, "logs/.gitignore", "!keep2.txt\n")
    r = IgnoreRules.for_root(tmp_path)
    assert r.is_ignored("logs", True)
    assert r.is_ignored("logs/keep.txt", False)
    assert r.is_ignored("logs/keep2.txt", False)


def test_ignore_and_rgignore_take_precedence(tmp_path: Path) -> None:
    write(tmp_path, ".gitignore", "*.gen\n")
    write(tmp_path, ".ignore", "!a.gen\n")
    write(tmp_path, ".rgignore", "b.txt\n")
    r = IgnoreRules.for_root(tmp_path)
    assert r.is_ignored("x.gen", False)
    assert not r.is_ignored("a.gen", False)
    assert r.is_ignored("b.txt", False)


def test_info_exclude_and_parent_gitignore(tmp_path: Path) -> None:
    write(tmp_path, ".git/info/exclude", "secret.txt\n")
    write(tmp_path, ".gitignore", "proj/generated/\n*.bak\n")
    root = tmp_path / "proj"
    write(root, "a.py")
    r = IgnoreRules.for_root(root)
    assert r.is_ignored("secret.txt", False)
    assert r.is_ignored("sub/secret.txt", False)
    assert r.is_ignored("x.bak", False)
    assert r.is_ignored("generated", True)
    assert r.is_ignored("generated/x.py", False)
    assert not r.is_ignored("a.py", False)


def test_worktree_dotgit_file(tmp_path: Path) -> None:
    main = tmp_path / "main"
    write(main, ".git/info/exclude", "wt_secret\n")
    write(main, ".git/worktrees/w1/commondir", "../..\n")
    wt = tmp_path / "w1"
    write(wt, ".git", f"gitdir: {main / '.git' / 'worktrees' / 'w1'}\n")
    found = find_git_dir(str(wt / "sub"))
    assert found is not None
    top, common = found
    assert Path(top) == wt
    assert Path(common).resolve() == (main / ".git").resolve()
    r = IgnoreRules.for_root(wt)
    assert r.is_ignored("wt_secret", False)
    assert r.is_ignored(".git", False)  # the .git *file* is a built-in ignore too


def test_no_repo_still_applies_gitignore(tmp_path: Path) -> None:
    # like rg --no-require-git
    write(tmp_path, ".gitignore", "*.o\n")
    assert IgnoreRules.for_root(tmp_path).is_ignored("a.o", False)


def test_use_ignore_files_false(tmp_path: Path) -> None:
    write(tmp_path, ".gitignore", "*.o\n")
    r = IgnoreRules.for_root(tmp_path, ["x"], use_ignore_files=False)
    assert not r.is_ignored("a.o", False)
    assert r.is_ignored("x", True)


def test_invalidate_rereads(tmp_path: Path) -> None:
    write(tmp_path, ".gitignore", "a.txt\n")
    r = IgnoreRules.for_root(tmp_path)
    assert r.is_ignored("a.txt", False)
    write(tmp_path, ".gitignore", "b.txt\n")
    assert r.is_ignored("a.txt", False)  # cached
    r.invalidate("")
    assert not r.is_ignored("a.txt", False)
    assert r.is_ignored("b.txt", False)


def test_entry_fast_path_matches_full_check(tmp_path: Path) -> None:
    write(tmp_path, ".gitignore", "*.log\n!keep.log\nbuild/\n")
    write(tmp_path, "src/.gitignore", "gen/\n")
    r = IgnoreRules.for_root(tmp_path, ["*.min.js"])
    cases = [
        ("", "a.log", False),
        ("", "keep.log", False),
        ("src", "gen", True),
        ("src", "gen", False),
        ("src", "app.min.js", False),
        ("src", "__pycache__", True),
        ("src/x", "build", True),
        ("src/x", "ok.py", False),
    ]
    for parent, name, is_dir in cases:
        rel = f"{parent}/{name}" if parent else name
        assert r.is_ignored_entry(parent, name, is_dir) == r.is_ignored(rel, is_dir), rel


def test_editor_local_state_folder_is_always_excluded(tmp_path: Path) -> None:
    # .untitled/local (core/project_state.py): never indexed, searched, watched or synced,
    # whatever the ignore files say and also without them (plugin watches, MicroPython sync)
    write(tmp_path, ".gitignore", "!.untitled/\n")
    for use_files in (True, False):
        r = IgnoreRules.for_root(tmp_path, use_ignore_files=use_files)
        assert r.is_ignored(".untitled/local", True)
        assert r.is_ignored(".untitled/local/session.json", False)
        assert r.is_ignored(".untitled/local/plugin-storage/x.json", False)
        assert r.is_ignored("sub/.untitled/local/session.json", False)  # a nested project
        assert r.is_excluded(".untitled/local", True)
        assert r.is_ignored_entry(".untitled", "local", True)
        assert not r.is_ignored(".untitled", True)
        assert not r.is_ignored(".untitled/project.json", False)
        assert not r.is_ignored(".untitled/launch.json", False)
        assert not r.is_ignored(".untitled/localx", True)
        assert not r.is_ignored("local", True)
        assert not r.is_ignored("x.untitled/local", True)
    assert "!**/.untitled/local" in IgnoreRules.for_root(tmp_path).rg_globs()
    assert IgnoreRules(tmp_path, builtin_paths=()).is_ignored(".untitled/local/a", False) is False


def test_rg_globs(tmp_path: Path) -> None:
    r = IgnoreRules.for_root(tmp_path, ["node_modules", "*.min.js"], use_ignore_files=False)
    globs = r.rg_globs()
    assert "!.git" in globs
    assert "!__pycache__" in globs
    assert globs[-2:] == ["!node_modules", "!*.min.js"]


def test_tree_ignored_mode_defaults_to_dim() -> None:
    assert TREE_IGNORED_MODES[0] == "dim"
    assert tree_ignored_mode("hide") == "hide"
    assert tree_ignored_mode(" Show ") == "show"
    for bad in ("", "grey", None, 1, True):
        assert tree_ignored_mode(bad) == "dim"


@pytest.mark.parametrize(
    ("mode", "ignored", "want"),
    [
        ("dim", True, "dim"),
        ("dim", False, "normal"),
        ("hide", True, None),
        ("hide", False, "normal"),
        ("show", True, "normal"),
        ("show", False, "normal"),
        ("bogus", True, "dim"),  # unknown → the default
    ],
)
def test_tree_visibility_modes(mode: str, ignored: bool, want: str | None) -> None:
    assert tree_visibility(mode, always_hidden=False, ignored=ignored) == want


@pytest.mark.parametrize("mode", ["dim", "hide", "show"])
def test_always_hidden_entries_stay_hidden_in_every_mode(mode: str) -> None:
    assert tree_visibility(mode, always_hidden=True, ignored=True) is None
    assert tree_visibility(mode, always_hidden=True, ignored=False) is None


BAD_LINES = "*.log\n!\nbin\\\n[z-a]\nbuild/\n"


def test_invalid_ignore_lines_are_skipped_not_fatal(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    # One line pathspec rejects used to raise on every query of the whole project.
    write(tmp_path, ".gitignore", BAD_LINES)
    write(tmp_path, "sub/.ignore", "[z-a]\n*.tmp\n")
    git = tmp_path / ".git" / "info"
    git.mkdir(parents=True)
    (git / "exclude").write_text("!\n*.bak\n", encoding="utf-8")
    with caplog.at_level("WARNING", logger="untitled3000.core.ignore"):
        r = IgnoreRules.for_root(tmp_path, ["[z-a]", "dist"])
        assert r.is_ignored("x.log", False)
        assert r.is_ignored("build", True)
        assert r.is_ignored("sub/a.tmp", False)
        assert r.is_ignored("a.bak", False)
        assert r.is_ignored("dist/a.js", False)
        assert not r.is_ignored("main.py", False)
        assert not r.is_ignored_entry("", "main.py", False)
        assert not r.is_ignored("sub/main.py", False)
    warned = [m for m in caplog.messages if "invalid pattern" in m]
    # each bad line is reported once: the result is cached, not recompiled per query
    assert len(warned) == 6
    r.is_ignored("sub/b.tmp", False)
    assert len([m for m in caplog.messages if "invalid pattern" in m]) == 6


def test_compile_lines_keeps_order_of_valid_lines() -> None:
    from untitled3000.core.ignore import compile_lines, valid_lines

    lines = ["*.txt", "!", "!keep.txt"]
    assert list(valid_lines(lines)) == ["*.txt", "!keep.txt"]
    spec = compile_lines(lines)
    assert spec.match_file("a.txt")
    assert not spec.match_file("keep.txt")
    assert valid_lines(["a", "b"]) == ["a", "b"]
