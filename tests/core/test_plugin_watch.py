"""The pure rules of the plugins' file watching (``core/plugin_watch.py``, Plugin API 1.3.0):
what a watch covers, which paths match, how a debounce window's events are coalesced."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from untitled3000.core.plugin_watch import (
    MAX_TARGETS,
    BatchItem,
    EventBatch,
    Matcher,
    TreeSpec,
    check_debounce,
    flush_delay,
    is_editor_temp,
    plan_watch,
    relative_to,
)

ROOT = Path(os.path.abspath("proj"))


# == plan_watch =================================================================================
def test_concrete_paths_and_globs_are_told_apart() -> None:
    plan = plan_watch(["app.py", Path("lib/*.py"), "src/*.py", "*.toml"], ROOT, recursive=True)
    assert plan.paths == (ROOT / "app.py", ROOT / "lib" / "*.py")  # a Path is never a glob
    assert plan.trees == (TreeSpec(ROOT, ("src/*.py", "*.toml"), True),)


def test_a_single_target_and_absolute_paths() -> None:
    other = Path(os.path.abspath("elsewhere")) / "x.py"
    assert plan_watch(str(other), None, recursive=True).paths == (other,)
    assert plan_watch(other, ROOT, recursive=False).paths == (other,)


def test_duplicates_are_watched_once() -> None:
    plan = plan_watch(["a.py", "./a.py", "*.py", "*.py"], ROOT, recursive=True)
    assert plan.paths == (ROOT / "a.py",)
    assert plan.trees == (TreeSpec(ROOT, ("*.py",), True),)


def test_absolute_glob_watches_its_literal_folders() -> None:
    base = Path(os.path.abspath("models"))
    plan = plan_watch(str(base / "**" / "*.step"), ROOT, recursive=False)
    assert plan.trees == (TreeSpec(base, ("**/*.step",), True),)
    plan = plan_watch(str(base / "*.step"), ROOT, recursive=False)
    assert plan.trees == (TreeSpec(base, ("*.step",), False),)  # direct entries only


def test_non_recursive_names_need_no_deep_watch_but_paths_do() -> None:
    plan = plan_watch(["*.py", "src/*.py"], ROOT, recursive=False)
    assert plan.trees == (TreeSpec(ROOT, ("*.py",), False), TreeSpec(ROOT, ("src/*.py",), True))


@pytest.mark.parametrize(
    ("value", "error"),
    [
        ([], ValueError),
        ("", ValueError),
        (["  "], ValueError),
        (42, TypeError),
        ([42], TypeError),
        (b"x", TypeError),
        (["x"] * (MAX_TARGETS + 1), ValueError),
        ("../*.py", ValueError),
    ],
)
def test_bad_targets(value: object, error: type[Exception]) -> None:
    with pytest.raises(error):
        plan_watch(value, ROOT, recursive=True)


def test_relative_targets_need_a_root() -> None:
    with pytest.raises(ValueError, match="relative"):
        plan_watch("app.py", None, recursive=True)
    with pytest.raises(ValueError, match="relative"):
        plan_watch("*.py", None, recursive=True)
    with pytest.raises(TypeError):
        plan_watch("a.py", ROOT, recursive=1)  # type: ignore[arg-type]


def test_debounce_and_flush_delay() -> None:
    assert check_debounce(0) == 0 and check_debounce(10_000) == 10_000
    for bad, err in ((-1, ValueError), (10_001, ValueError), (True, TypeError), (0.5, TypeError)):
        with pytest.raises(err):
            check_debounce(bad)
    assert flush_delay(0.0, 0.0, 0.0, 0.2) == pytest.approx(0.2)
    assert flush_delay(0.0, 0.1, 0.15, 0.2) == pytest.approx(0.15)  # after the last event
    assert flush_delay(0.0, 0.95, 0.95, 0.2) == pytest.approx(0.05)  # at most 1 s after the first
    assert flush_delay(0.0, 3.0, 3.0, 1.0) == pytest.approx(1.0)  # 4 x debounce
    assert flush_delay(0.0, 0.0, 0.0, 0.0) == 0.0


# == Matcher ====================================================================================
def _m(
    patterns: tuple[str, ...], *, recursive: bool = True, excludes: tuple[str, ...] = ()
) -> Matcher:
    return Matcher(
        TreeSpec(ROOT, patterns),
        recursive=recursive,
        case_sensitive=True,
        project_root=ROOT,
        excludes=excludes,
    )


def test_name_patterns_match_at_any_depth_when_recursive() -> None:
    m = _m(("*.py",))
    assert m.matches(ROOT / "a.py")
    assert m.matches(ROOT / "pkg" / "deep" / "b.py")
    assert not m.matches(ROOT / "a.txt")
    assert not m.matches(ROOT)  # the base itself
    assert not m.matches(ROOT.parent / "x.py")  # outside
    flat = _m(("*.py",), recursive=False)
    assert flat.matches(ROOT / "a.py") and not flat.matches(ROOT / "pkg" / "b.py")


def test_path_patterns_match_the_relative_path() -> None:
    m = _m(("src/*.py", "models/**/*.{step,stl}"))
    assert m.matches(ROOT / "src" / "a.py")
    assert not m.matches(ROOT / "src" / "sub" / "a.py")
    assert m.matches(ROOT / "models" / "a.step")
    assert m.matches(ROOT / "models" / "x" / "y" / "a.stl")
    assert not m.matches(ROOT / "a.step")


def test_project_excludes_and_builtin_names_apply_to_globs() -> None:
    m = _m(("*.py",), excludes=("build/", "*_gen.py"))
    assert not m.matches(ROOT / ".git" / "hooks" / "x.py")
    assert not m.matches(ROOT / "pkg" / "__pycache__" / "a.py")
    assert not m.matches(ROOT / "build" / "a.py")
    assert not m.matches(ROOT / "api_gen.py")
    assert m.matches(ROOT / "app.py")
    assert m.ignored(ROOT / "build" / "a.py") and not m.ignored(ROOT / "app.py")


def test_a_named_folder_reports_everything_in_it() -> None:
    folder = ROOT / ".git"
    spec = TreeSpec(folder)
    m = Matcher(spec, recursive=True, case_sensitive=True, project_root=ROOT, excludes=("*",))
    assert m.matches(folder / "HEAD") and m.matches(folder / "refs" / "heads" / "main")
    flat = Matcher(spec, recursive=False, case_sensitive=True, project_root=ROOT)
    assert flat.matches(folder / "HEAD") and not flat.matches(folder / "refs" / "x")


def test_editor_temp_files_never_match() -> None:
    assert is_editor_temp(".app.py.u3k-tmp-1234")  # before 0.6
    assert is_editor_temp(".app.py.3f9a0c1d2e4b5a67.u3k-tmp")
    assert not is_editor_temp("app.py") and not is_editor_temp(".app.py.u3k-tmp-")
    assert not _m(("*",)).matches(ROOT / ".app.py.u3k-tmp-99")
    assert not Matcher(TreeSpec(ROOT), recursive=True, case_sensitive=True).matches(
        ROOT / ".a.u3k-tmp-1"
    )


def test_case_insensitive_matching() -> None:
    m = Matcher(TreeSpec(ROOT, ("*.PY",)), recursive=True, case_sensitive=False)
    assert m.matches(Path(str(ROOT).upper()) / "A.py")
    assert relative_to("C:/Proj/A/b.py", "c:\\proj", case_sensitive=False) == "A/b.py"
    assert relative_to("C:/Proj", "c:/proj/", case_sensitive=False) == ""
    assert relative_to("C:/Proj2/x", "C:/Proj", case_sensitive=True) is None


# == EventBatch =================================================================================
A, B, C = ROOT / "a.py", ROOT / "b.py", ROOT / "c.py"


def _drain(batch: EventBatch) -> list[tuple[str, str, str | None]]:
    return [(i.kind, i.path.name, i.dest.name if i.dest else None) for i in batch.drain()]


def test_single_events_pass_through() -> None:
    b = EventBatch()
    b.add("modified", A, (1, 2))
    b.add("created", B, (3, 4))
    b.add("deleted", C)
    items = b.drain()
    assert items == [
        BatchItem("modified", A, None, (1, 2)),
        BatchItem("created", B, None, (3, 4)),
        BatchItem("deleted", C),
    ]
    assert not b and len(b) == 0


def test_coalescing_per_path() -> None:
    b = EventBatch()
    b.add("created", A)
    b.add("modified", A)
    b.add("deleted", A)  # a temporary file: nothing
    b.add("deleted", B)
    b.add("created", B, (5, 6))  # replaced: modified
    b.add("modified", C)
    b.add("modified", C, (7, 8))
    assert b.drain() == [
        BatchItem("modified", B, None, (5, 6)),
        BatchItem("modified", C, None, (7, 8)),
    ]


def test_a_move_alone_is_one_event() -> None:
    b = EventBatch()
    b.add_move(A, B, (1, 1))
    assert b.drain() == [BatchItem("moved", A, B, (1, 1))]


def test_a_move_touched_again_becomes_delete_and_create() -> None:
    b = EventBatch()
    b.add_move(A, B, (1, 1))
    b.add("modified", B, (2, 2))
    assert _drain(b) == [("deleted", "a.py", None), ("created", "b.py", None)]
    b.add_move(A, B)
    b.add("created", A)  # a new a.py
    assert _drain(b) == [("modified", "a.py", None), ("created", "b.py", None)]


def test_a_move_onto_a_known_path_and_chains() -> None:
    b = EventBatch()
    b.add("deleted", B)  # an atomic save of b.py: b.py goes, the temp file is renamed onto it
    b.add_move(A, B, (9, 9))
    assert b.drain() == [BatchItem("modified", B, None, (9, 9)), BatchItem("deleted", A)]
    b.add_move(A, B)
    b.add_move(B, C)  # a → b → c
    assert _drain(b) == [("deleted", "a.py", None), ("created", "c.py", None)]


def test_case_insensitive_batches_fold_paths() -> None:
    b = EventBatch(case_sensitive=False)
    b.add("created", A)
    b.add("deleted", Path(str(A).upper()))
    assert b.drain() == []


def test_the_api_names_the_same_limit() -> None:
    from untitled3000 import api
    from untitled3000.core import plugin_watch

    assert api.MAX_WATCHES == plugin_watch.MAX_WATCHES
    ev = api.FileEvent(A, "moved", B)
    assert (ev.path, ev.kind, ev.dest) == (A, "moved", B)
    assert api.FileEvent(A, "created").dest is None
