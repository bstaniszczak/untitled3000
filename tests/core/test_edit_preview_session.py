"""The edit preview's session state and page-message validation (core/edit_preview_session.py)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from untitled3000.core import edit_preview as P
from untitled3000.core import edit_preview_session as S
from untitled3000.core import workspace_edit as W
from untitled3000.core.text_edits import plan_workspace_edit
from untitled3000.core.uris import path_to_uri


def r(sl: int, sc: int, el: int, ec: int) -> dict[str, Any]:
    return {"start": {"line": sl, "character": sc}, "end": {"line": el, "character": ec}}


def doc_edit(path: Path, *edits: tuple[dict[str, Any], str]) -> dict[str, Any]:
    return {
        "textDocument": {"uri": path_to_uri(path), "version": None},
        "edits": [{"range": rng, "newText": t} for rng, t in edits],
    }


class Calls:
    def __init__(self) -> None:
        self.applied: list[frozenset[str]] = []
        self.cancelled: list[str] = []


def make(tmp_path: Path) -> tuple[S.PreviewSession, Calls, list[str]]:
    a, b = tmp_path / "a.py", tmp_path / "b.py"
    text_a = "\n".join(f"v{i} = foo" for i in range(10)) + "\n"
    plan = plan_workspace_edit(
        {
            "documentChanges": [
                doc_edit(a, (r(1, 5, 1, 8), "bar"), (r(8, 5, 8, 8), "bar")),
                doc_edit(b, (r(0, 0, 0, 3), "bar")),
            ]
        }
    )
    targets = tuple(W.file_targets(plan))
    texts = {targets[0].key: text_a, targets[1].key: "foo = 1\n"}
    calls = Calls()
    req = S.PreviewRequest(
        "Rename foo → bar",
        plan,
        targets,
        tuple(P.build_previews(targets, texts)),
        tmp_path,
        "user",
        calls.applied.append,
        calls.cancelled.append,
    )
    return S.PreviewSession(req), calls, [t.key for t in targets]


# -- message validation -------------------------------------------------------------------


@pytest.mark.parametrize(
    "data",
    [
        None,
        "apply",
        [],
        {},
        {"type": 3},
        {"type": "nope"},
        {"type": "toggle"},
        {"type": "toggle", "key": "k"},
        {"type": "toggle", "key": "k", "checked": 1},
        {"type": "toggle", "key": "", "checked": True},
        {"type": "toggle", "key": 5, "checked": True},
        {"type": "toggle", "key": "k" * (S.MAX_KEY + 1), "checked": True},
        {"type": "expand", "key": "k", "open": "yes"},
        {"type": "select"},
        {"type": "select", "all": None},
        {"type": "open", "key": "k", "side": "left", "line": 3},
        {"type": "open", "key": "k", "side": "new", "line": "3"},
        {"type": "open", "key": "k", "side": "new", "line": True},
        {"type": "open", "key": "k", "side": "new", "line": -1},
        {"type": "open", "key": "k", "side": "new", "line": S.MAX_LINE + 1},
        {"type": "open", "key": "k", "side": "new", "line": 1.5},
    ],
)
def test_malformed_messages_are_refused(data: Any) -> None:
    assert S.parse_command(data) is None


def test_well_formed_messages_parse() -> None:
    assert S.parse_command({"type": "apply", "junk": 1}) == S.Command("apply")
    assert S.parse_command({"type": "cancel"}) == S.Command("cancel")
    assert S.parse_command({"type": "refresh"}) == S.Command("refresh")
    assert S.parse_command({"type": "select", "all": False}) == S.Command("select", flag=False)
    assert S.parse_command({"type": "toggle", "key": "k", "checked": True}) == S.Command(
        "toggle", "k", True
    )
    assert S.parse_command({"type": "expand", "key": "k", "open": False}) == S.Command(
        "expand", "k", False
    )
    assert S.parse_command({"type": "open", "key": "k", "side": "old", "line": 7}) == S.Command(
        "open", "k", side="old", line=7
    )


# -- state --------------------------------------------------------------------------------


def test_initial_state_everything_checked(tmp_path: Path) -> None:
    s, _, keys = make(tmp_path)
    wire = s.state_wire()
    json.dumps(wire)
    assert wire["type"] == "state" and wire["title"] == "Rename foo → bar"
    assert wire["summary"] == "2 files, 3 changes"
    assert wire["checked"] == sorted(keys) and wire["warning"] == ""
    assert wire["canApply"] is True and wire["canRefresh"] is False
    assert [f["path"] for f in wire["files"]] == ["a.py", "b.py"]
    assert all("diff" not in f for f in wire["files"])


def test_confirmation_notes_travel_in_the_state(tmp_path: Path) -> None:
    s, _, _ = make(tmp_path)
    assert s.state_wire()["notes"] == []
    s.request.notes = ("Rename in strings",)
    assert s.state_wire()["notes"] == ["Rename in strings"]


def test_summary_is_singular_for_one(tmp_path: Path) -> None:
    assert S.plural(1, "file") == "1 file" and S.plural(0, "change") == "0 changes"


def test_unchecking_warns_and_none_checked_blocks_apply(tmp_path: Path) -> None:
    s, _, keys = make(tmp_path)
    assert s.handle(S.Command("toggle", keys[1], False)) is None
    wire = s.state_wire()
    assert wire["checked"] == [keys[0]] and wire["warning"] == S.PARTIAL_WARNING
    assert s.selected() == {keys[0]}
    s.handle(S.Command("select", flag=False))
    assert s.state_wire()["canApply"] is False and s.handle(S.Command("apply")) is None
    s.handle(S.Command("select", flag=True))
    assert s.state_wire()["warning"] == "" and s.handle(S.Command("apply")) == "apply"


def test_toggle_unknown_key_changes_nothing(tmp_path: Path) -> None:
    s, _, keys = make(tmp_path)
    assert s.handle(S.Command("toggle", "other", False)) is None
    assert s.handle(S.Command("expand", "other", True)) is None
    assert s.handle(S.Command("open", "other", side="new", line=1)) is None
    assert s.checked == set(keys) and not s.expanded


def test_expand_only_expandable_files_and_sends_rows_on_demand(tmp_path: Path) -> None:
    s, _, keys = make(tmp_path)
    s.handle(S.Command("expand", keys[1], True))  # b.py: one change, not expandable
    assert not s.expanded
    s.handle(S.Command("expand", keys[0], True))
    wire = s.state_wire()
    assert "rows" in wire["files"][0]["diff"] and "diff" not in wire["files"][1]
    s.handle(S.Command("expand", keys[0], False))
    assert "diff" not in s.state_wire()["files"][0]


def test_cancel_always_apply_follows_stale_and_busy(tmp_path: Path) -> None:
    s, _, _ = make(tmp_path)
    s.mark_stale("a.py: the file changed — run it again")
    wire = s.state_wire()
    assert wire["stale"].startswith("a.py") and wire["canApply"] is False
    assert wire["canRefresh"] is True
    assert s.handle(S.Command("apply")) is None
    assert s.handle(S.Command("refresh")) == "refresh"
    assert s.handle(S.Command("cancel")) == "cancel"
    s2, _, keys = make(tmp_path)
    assert s2.handle(S.Command("refresh")) is None  # nothing is stale
    s2.busy = True
    assert s2.handle(S.Command("toggle", keys[0], False)) is None
    assert s2.handle(S.Command("apply")) is None
    assert s2.handle(S.Command("cancel")) == "cancel"
    s2.mark_stale("x")
    assert not s2.busy


def test_open_maps_to_the_line_in_the_file_now(tmp_path: Path) -> None:
    s, _, keys = make(tmp_path)
    a = s.previews[0]
    assert s.handle(S.Command("open", keys[0], side="old", line=9)) == S.OpenAt(a.path, 9)
    # a new-side line maps to the old line of the same row
    assert s.handle(S.Command("open", keys[0], side="new", line=2)) == S.OpenAt(a.path, 2)
    # a line that is not in the diff stays as given
    assert s.handle(S.Command("open", keys[0], side="new", line=500)) == S.OpenAt(a.path, 500)
    assert s.handle(S.Command("open", keys[0], side="old", line=0)) == S.OpenAt(a.path, 1)


def test_old_line_of_an_inserted_line_is_the_one_before(tmp_path: Path) -> None:
    f = tmp_path / "a.py"
    plan = plan_workspace_edit({"documentChanges": [doc_edit(f, (r(1, 0, 1, 0), "new\n"))]})
    (pv,) = P.build_previews(W.file_targets(plan), {W.path_key(f): "a\nb\nc\n"})
    assert S.old_line(pv, "new", 2) == 1  # the inserted line: the old line above it
    assert S.old_line(pv, "new", 3) == 2
