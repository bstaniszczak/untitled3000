from __future__ import annotations

from typing import Any

import pytest

from untitled3000.core.text_edits import (
    CreateFile,
    DeleteFile,
    OverlappingEditsError,
    RenameFile,
    TextEdit,
    TextFileEdit,
    WorkspaceEditError,
    apply_plan_in_memory,
    apply_text_edits,
    plan_workspace_edit,
    text_edit_from_lsp,
    to_replacements,
)
from untitled3000.core.textpos import LineIndex, Pos, Span


def r(l1: int, c1: int, l2: int, c2: int) -> dict[str, Any]:
    return {"start": {"line": l1, "character": c1}, "end": {"line": l2, "character": c2}}


def te(l1: int, c1: int, l2: int, c2: int, text: str) -> dict[str, Any]:
    return {"range": r(l1, c1, l2, c2), "newText": text}


def apply_via_replacements(text: str, edits: list[dict[str, Any]]) -> str:
    """What the editor adapter does: descending (start, end, text) on the byte buffer."""
    data = bytearray(text.encode())
    for a, b, new in to_replacements(LineIndex(text), edits):
        data[a:b] = new.encode()
    return data.decode()


@pytest.mark.parametrize("apply", [apply_text_edits, apply_via_replacements])
def test_basic_multibyte(apply: Any) -> None:
    text = "zażółć = 1\nprint(zażółć)\n"
    n = len("zażółć".encode())
    edits = [te(0, 0, 0, n, "gęś"), te(1, 6, 1, 6 + n, "gęś")]
    assert apply(text, edits) == "gęś = 1\nprint(gęś)\n"


@pytest.mark.parametrize("apply", [apply_text_edits, apply_via_replacements])
def test_same_position_inserts_keep_order(apply: Any) -> None:
    edits = [te(0, 1, 0, 1, "A"), te(0, 1, 0, 1, "B"), te(0, 1, 0, 1, "😀")]
    assert apply("xy", edits) == "xAB😀y"


@pytest.mark.parametrize("apply", [apply_text_edits, apply_via_replacements])
def test_insert_and_replace_at_same_start(apply: Any) -> None:
    text = "0123456789"
    assert apply(text, [te(0, 5, 0, 5, "I"), te(0, 5, 0, 8, "R")]) == "01234IR89"
    assert apply(text, [te(0, 5, 0, 8, "R"), te(0, 5, 0, 5, "I")]) == "01234RI89"
    # an insert at the end of a replacement is adjacent, not overlapping
    assert apply(text, [te(0, 2, 0, 5, "R"), te(0, 5, 0, 5, "I")]) == "01RI56789"


@pytest.mark.parametrize("apply", [apply_text_edits, apply_via_replacements])
def test_unsorted_and_multiline(apply: Any) -> None:
    text = "a\r\nb\rc\nd"
    edits = [te(3, 0, 3, 1, "D"), te(0, 1, 2, 0, "-")]
    assert apply(text, edits) == "a-c\nD"


def test_clamping() -> None:
    text = "ab\ncd"
    assert apply_text_edits(text, [te(0, 50, 0, 99, "!")]) == "ab!\ncd"
    assert apply_text_edits(text, [te(5, 0, 9, 0, "\nEOF")]) == "ab\ncd\nEOF"
    # column inside a multi-byte character snaps to its start
    assert apply_text_edits("ł", [te(0, 1, 0, 1, "x")]) == "xł"


def test_overlap_rejected() -> None:
    with pytest.raises(OverlappingEditsError):
        apply_text_edits("0123456789", [te(0, 1, 0, 5, "a"), te(0, 4, 0, 6, "b")])
    with pytest.raises(OverlappingEditsError):
        apply_text_edits("0123456789", [te(0, 1, 0, 5, "a"), te(0, 1, 0, 3, "b")])
    with pytest.raises(OverlappingEditsError):
        apply_text_edits("0123456789", [te(0, 1, 0, 5, "a"), te(0, 3, 0, 3, "b")])


def test_from_lsp_variants() -> None:
    ann = {"range": r(0, 0, 0, 1), "newText": "x", "annotationId": "a1"}
    assert text_edit_from_lsp(ann) == TextEdit(Span(Pos(0, 0), Pos(0, 1)), "x", "a1")
    ire = {"insert": r(0, 0, 0, 1), "replace": r(0, 0, 0, 3), "newText": "y"}
    assert text_edit_from_lsp(ire).range == Span(Pos(0, 0), Pos(0, 1))
    mixed = [TextEdit(Span(Pos(0, 0), Pos(0, 0)), "T"), te(0, 1, 0, 1, "M")]
    assert apply_text_edits("ab", mixed) == "TaMb"


def test_replacements_descending() -> None:
    reps = to_replacements(LineIndex("abc\ndef"), [te(0, 0, 0, 1, "X"), te(1, 1, 1, 2, "Y")])
    assert reps == [(5, 6, "Y"), (0, 1, "X")]


# -- workspace edits ---------------------------------------------------------------------


def test_plan_from_changes() -> None:
    plan = plan_workspace_edit({"changes": {"file:///a": [te(0, 0, 0, 0, "x")], "file:///b": []}})
    assert [type(o) for o in plan.operations] == [TextFileEdit, TextFileEdit]
    assert plan.uris() == ["file:///a", "file:///b"]
    assert plan.text_edit_count() == 1
    assert plan_workspace_edit(None).empty


def test_plan_document_changes_preferred_and_ordered() -> None:
    we = {
        "changes": {"file:///ignored": [te(0, 0, 0, 0, "x")]},
        "documentChanges": [
            {"kind": "create", "uri": "file:///n", "options": {"ignoreIfExists": True}},
            {
                "textDocument": {"uri": "file:///n", "version": None},
                "edits": [{"range": r(0, 0, 0, 0), "newText": "hej ą", "annotationId": "c"}],
            },
            {"kind": "rename", "oldUri": "file:///n", "newUri": "file:///m"},
            {"kind": "delete", "uri": "file:///d", "options": {"recursive": True}},
            {"textDocument": {"uri": "file:///m", "version": 7}, "edits": []},
        ],
        "changeAnnotations": {"c": {"label": "Create", "needsConfirmation": True}},
    }
    plan = plan_workspace_edit(we)
    ops = plan.operations
    assert ops[0] == CreateFile("file:///n", ignore_if_exists=True)
    assert isinstance(ops[1], TextFileEdit) and ops[1].version is None
    assert ops[1].edits[0].annotation_id == "c"
    assert ops[2] == RenameFile("file:///n", "file:///m")
    assert ops[3] == DeleteFile("file:///d", recursive=True)
    assert isinstance(ops[4], TextFileEdit) and ops[4].version == 7
    assert plan.annotations["c"].label == "Create"
    assert plan.annotations["c"].needs_confirmation
    assert "file:///ignored" not in plan.uris()

    texts = {"file:///d": "", "file:///d/x": "1"}
    out = apply_plan_in_memory(plan, texts)
    assert out == {"file:///m": "hej ą"}
    assert texts == {"file:///d": "", "file:///d/x": "1"}  # input untouched


def test_in_memory_errors_and_options() -> None:
    def run(*changes: dict[str, Any], texts: dict[str, str]) -> dict[str, str]:
        return apply_plan_in_memory(plan_workspace_edit({"documentChanges": list(changes)}), texts)

    with pytest.raises(WorkspaceEditError):
        run({"kind": "create", "uri": "a"}, texts={"a": "x"})
    assert run(
        {"kind": "create", "uri": "a", "options": {"overwrite": True}}, texts={"a": "x"}
    ) == {"a": ""}
    assert run(
        {"kind": "create", "uri": "a", "options": {"overwrite": True, "ignoreIfExists": True}},
        texts={"a": "x"},
    ) == {"a": ""}
    with pytest.raises(WorkspaceEditError):
        run({"kind": "rename", "oldUri": "a", "newUri": "b"}, texts={"a": "1", "b": "2"})
    assert run(
        {"kind": "rename", "oldUri": "a", "newUri": "b", "options": {"ignoreIfExists": True}},
        texts={"a": "1", "b": "2"},
    ) == {"a": "1", "b": "2"}
    with pytest.raises(WorkspaceEditError):
        run({"kind": "rename", "oldUri": "zz", "newUri": "b"}, texts={})
    with pytest.raises(WorkspaceEditError):
        run({"kind": "delete", "uri": "a"}, texts={})
    assert (
        run({"kind": "delete", "uri": "a", "options": {"ignoreIfNotExists": True}}, texts={}) == {}
    )
    with pytest.raises(WorkspaceEditError):
        run({"kind": "delete", "uri": "d"}, texts={"d/x": ""})
    with pytest.raises(WorkspaceEditError):
        run({"textDocument": {"uri": "q", "version": 1}, "edits": []}, texts={})


def test_sequential_edits_of_same_document() -> None:
    we = {
        "documentChanges": [
            {"textDocument": {"uri": "u", "version": 1}, "edits": [te(0, 0, 0, 0, "ab")]},
            {"textDocument": {"uri": "u", "version": 2}, "edits": [te(0, 1, 0, 2, "Ł")]},
        ]
    }
    assert apply_plan_in_memory(plan_workspace_edit(we), {"u": ""}) == {"u": "aŁ"}


def test_to_replacements_never_split_a_character() -> None:
    # a server column inside "ż" (2 bytes at 0..2): moved back to its first byte
    text = "żx = 1\n"
    reps = to_replacements(LineIndex(text), [{"range": r(0, 1, 0, 3), "newText": "y"}])
    assert reps == [(0, 3, "y")]
    assert apply_text_edits(text, [{"range": r(0, 1, 0, 3), "newText": "y"}]) == "y = 1\n"
