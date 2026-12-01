"""BreakpointStore: add/toggle/update, session state, shifting with edits, persistence."""

from __future__ import annotations

import os
from pathlib import Path

from untitled3000.core.breakpoints import (
    BreakpointStatus,
    BreakpointStore,
    FunctionBreakpoint,
)

P = os.path.abspath("proj/a.py")
Q = os.path.abspath("proj/b.py")


def lines(store: BreakpointStore, path: str = P) -> list[int]:
    return [b.line for b in store.for_path(path)]


def test_add_toggle_update_remove() -> None:
    s = BreakpointStore()
    a = s.add(P, 4)
    assert a.kind == "line" and a.enabled and not a.verified
    again = s.add(P, 4, condition="x > 1")  # same line: updated, not duplicated
    assert again.id == a.id and again.kind == "conditional" and len(s) == 1
    assert s.toggle(P, 4) is None and len(s) == 0
    b = s.toggle(P, 2)
    assert b is not None and lines(s) == [2]
    lp = s.add(P, 7, log_message="x={x}")
    assert lp.kind == "logpoint"
    hc = s.add(Q, 0, hit_condition=">= 3")
    assert hc.kind == "hit_count"
    assert s.update(lp.id, enabled=False).enabled is False
    assert s.paths() == [P, Q]
    assert [x.id for x in s.all()] == [b.id, lp.id, hc.id]
    rev = s.revision
    s.update(b.id, condition="")  # no change
    assert s.revision == rev
    s.set_all_enabled(False)
    assert not any(x.enabled for x in s.all())
    assert s.remove(hc.id) is not None and s.remove(hc.id) is None
    assert [x.line for x in s.remove_path(P)] == [2, 7] and len(s) == 0


def test_paths_compare_like_the_os() -> None:
    s = BreakpointStore()
    s.add(P, 1)
    other_spelling = P.upper() if os.name == "nt" else P
    s.add(other_spelling, 3)
    assert len(s.for_path(P)) == 2
    assert {b.path for b in s.all()} == {P}  # the first spelling is kept
    assert list(s.snapshot()) == [P]


def test_status_and_display_line() -> None:
    s = BreakpointStore()
    a = s.add(P, 4)
    b = s.add(P, 9)
    changed = s.apply_status(
        [
            BreakpointStatus(a.id, True, 5, "", 17),
            BreakpointStatus(b.id, False, None, "no code"),
            BreakpointStatus(999, True),
        ]
    )
    assert [c.id for c in changed] == [a.id, b.id]
    got = s.get(a.id)
    assert got is not None and got.display_line == 5 and got.adapter_id == 17
    assert s.at(P, 5) == got  # found at the line where it is drawn
    assert s.at(P, 4) == got  # and where it was set
    assert s.by_adapter_id(17) == got
    bad = s.get(b.id)
    assert bad is not None and bad.display_line == 9 and bad.message == "no code"
    assert len(s.clear_status()) == 2
    cleared = s.get(a.id)
    assert cleared is not None and not cleared.verified and cleared.actual_line is None
    moved = s.update(a.id, line=6)
    assert moved.line == 6 and moved.adapter_id is None


def test_shift_insertions() -> None:
    s = BreakpointStore()
    for n in (2, 5, 8):
        s.add(P, n)
    s.add(Q, 5)
    assert not s.shift(P, 9, 3)  # below every breakpoint
    assert s.shift(P, 5, 2, column=4)  # Enter in the middle of line 5: line 5 stays
    assert lines(s) == [2, 5, 10]
    assert s.shift(P, 5, 1, column=0)  # a line inserted *before* line 5
    assert lines(s) == [2, 6, 11]
    assert lines(s, Q) == [5]  # other files untouched
    assert not s.shift(P, 3, 0)


def test_shift_deletions_merge_and_keep_one() -> None:
    s = BreakpointStore()
    for n in (2, 4, 5, 9):
        s.add(P, n)
    # join lines 4..6 into line 3 from the middle of line 3: 4 and 5 land on 3 → keep the top
    assert s.shift(P, 3, -3, column=2)
    assert lines(s) == [2, 3, 6]
    s2 = BreakpointStore()
    top = s2.add(P, 3)
    low = s2.add(P, 4)
    # deletion from column 0 of line 3 to (4, …): line 4's remaining text is what stays
    assert s2.shift(P, 3, -1, column=0)
    assert [b.id for b in s2.for_path(P)] == [low.id] and lines(s2) == [3]
    assert s2.get(top.id) is None


def test_shift_moves_session_state_too() -> None:
    s = BreakpointStore()
    a = s.add(P, 4)
    s.apply_status([BreakpointStatus(a.id, True, 6)])
    s.shift(P, 0, 2, column=0)
    got = s.get(a.id)
    assert got is not None and (got.line, got.actual_line) == (6, 8)


def test_rename_path() -> None:
    s = BreakpointStore()
    a = s.add(P, 1)
    s.apply_status([BreakpointStatus(a.id, True, 1)])
    assert s.rename_path(P, Q) == 1
    got = s.get(a.id)
    assert got is not None and got.path == Q and not got.verified
    assert s.rename_path(P, Q) == 0


def test_json_round_trip_and_tolerance() -> None:
    s = BreakpointStore()
    s.add(P, 3, condition="x", hit_condition="2", log_message="m", enabled=False)
    s.add(Q, 0)
    s.function_breakpoints.append(FunctionBreakpoint("main", condition="True"))
    s.exception_filters = {"raised": True, "uncaught": False}
    s.exception_conditions = {"raised": "ValueError"}
    data = s.to_json()
    assert data["breakpoints"][0] == {
        "path": P,
        "line": 3,
        "condition": "x",
        "hit_condition": "2",
        "log_message": "m",
        "enabled": False,
    }
    back = BreakpointStore.from_json(data)
    assert back.to_json() == data and back.revision == 0
    junk = BreakpointStore.from_json(
        {
            "breakpoints": [{"path": P, "line": "3"}, {"line": 1}, "x", {"path": Q, "line": 2}],
            "exception_filters": {"raised": "yes", "uncaught": True},
            "function_breakpoints": 3,
        }
    )
    assert [b.line for b in junk.all()] == [2] and junk.exception_filters == {"uncaught": True}
    assert len(BreakpointStore.from_json(None)) == 0


def test_rename_and_remove_under_a_folder(tmp_path: Path) -> None:
    """Review: renaming / deleting in the file tree moved breakpoints of open tabs only."""
    src, other = tmp_path / "src", tmp_path / "srcx"
    st = BreakpointStore()
    st.add(str(src / "a.py"), 1)
    st.add(str(src / "pkg" / "b.py"), 2)
    st.add(str(other / "c.py"), 3)  # a sibling with the same prefix: not inside
    moved = st.rename_under(str(src), str(tmp_path / "lib"))
    assert sorted(Path(b).name for _, b in moved) == ["a.py", "b.py"]
    assert {Path(b.path) for b in st.all()} == {
        tmp_path / "lib" / "a.py",
        tmp_path / "lib" / "pkg" / "b.py",
        other / "c.py",
    }
    assert st.rename_under(str(tmp_path / "lib" / "a.py"), str(tmp_path / "lib" / "z.py"))
    assert Path(st.for_path(str(tmp_path / "lib" / "z.py"))[0].path).name == "z.py"
    gone = st.remove_under(str(tmp_path / "lib"))
    assert sorted(Path(p).name for p in gone) == ["b.py", "z.py"]
    assert [Path(b.path) for b in st.all()] == [other / "c.py"]
    assert st.remove_under(str(tmp_path / "nothing")) == []
