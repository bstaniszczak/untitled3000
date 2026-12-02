"""The edit preview's pure core (core/edit_preview.py): per-file diffs, selection, wire form."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from untitled3000.core import edit_preview as P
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


def plan_of(*changes: dict[str, Any]) -> Any:
    return plan_workspace_edit({"documentChanges": list(changes)})


def previews(
    plan: Any, texts: dict[Path, str], context: int = P.CONTEXT
) -> tuple[list[W.FileTarget], list[P.FilePreview]]:
    targets = W.file_targets(plan)
    by_key = {W.path_key(p): t for p, t in texts.items()}
    return targets, P.build_previews(targets, by_key, context=context)


def test_single_change_has_first_pair_and_spans(tmp_path: Path) -> None:
    f = tmp_path / "a.py"
    plan = plan_of(doc_edit(f, (r(1, 4, 1, 7), "bar")))
    _, (pv,) = previews(plan, {f: "x = 1\ny = foo(2)\nz = 3\n"})
    assert pv.new_text == "x = 1\ny = bar(2)\nz = 3\n"
    assert pv.changed_lines == 1 and not pv.expandable
    assert pv.first is not None and pv.first.old is not None and pv.first.new is not None
    assert (pv.first.old.line, pv.first.old.text) == (2, "y = foo(2)")
    assert (pv.first.new.line, pv.first.new.text) == (2, "y = bar(2)")
    assert pv.first.old.spans == ((4, 3),) and pv.first.new.spans == ((4, 3),)


def test_multi_line_edit_counts_lines_and_is_expandable(tmp_path: Path) -> None:
    f = tmp_path / "a.py"
    text = "\n".join(f"v{i} = foo" for i in range(30)) + "\n"
    edits = [(r(i, 5, i, 8), "bar") for i in (2, 3, 25)]
    _, (pv,) = previews(plan_of(doc_edit(f, *edits)), {f: text})
    assert pv.changed_lines == 3 and pv.expandable
    assert pv.first is not None and pv.first.old is not None
    assert pv.first.old.line == 3  # the first change, not the first line
    # context 3: two hunks (lines 2-3 and 25), not the whole file
    assert len(pv.diff.hunks) == 2


def test_edit_spanning_lines_counts_each_changed_line(tmp_path: Path) -> None:
    f = tmp_path / "a.py"
    plan = plan_of(doc_edit(f, (r(0, 1, 2, 1), "X")))  # joins three lines into one
    _, (pv,) = previews(plan, {f: "abc\ndef\nghi\ntail\n"})
    assert pv.new_text == "aXhi\ntail\n"
    assert pv.changed_lines == 3  # 3 removed, 1 added: paired as 3 change rows
    assert pv.expandable


def test_pure_insertion_and_deletion_sides(tmp_path: Path) -> None:
    f = tmp_path / "a.py"
    _, (ins,) = previews(plan_of(doc_edit(f, (r(1, 0, 1, 0), "new\n"))), {f: "a\nb\n"})
    assert ins.first is not None and ins.first.old is None
    assert ins.first.new is not None and (ins.first.new.line, ins.first.new.text) == (2, "new")
    _, (dele,) = previews(plan_of(doc_edit(f, (r(1, 0, 2, 0), ""))), {f: "a\nb\nc\n"})
    assert dele.first is not None and dele.first.new is None
    assert dele.first.old is not None and (dele.first.old.line, dele.first.old.text) == (2, "b")


def test_crlf_text_is_kept_and_diffed_per_line(tmp_path: Path) -> None:
    f = tmp_path / "a.py"
    text = "one\r\ntwo foo\r\nthree\r\n"
    _, (pv,) = previews(plan_of(doc_edit(f, (r(1, 4, 1, 7), "bar"))), {f: text})
    assert pv.new_text == "one\r\ntwo bar\r\nthree\r\n"
    assert pv.changed_lines == 1 and pv.first is not None
    assert pv.first.old is not None and pv.first.old.text == "two foo"  # no "\r"


def test_lone_cr_lines(tmp_path: Path) -> None:
    f = tmp_path / "a.py"
    text = "one\rtwo foo\rthree\r"
    _, (pv,) = previews(plan_of(doc_edit(f, (r(1, 4, 1, 7), "bar"))), {f: text})
    assert pv.new_text == "one\rtwo bar\rthree\r"
    assert pv.first is not None and pv.first.new is not None
    assert (pv.first.new.line, pv.first.new.text) == (2, "two bar")


def test_utf8_columns_with_non_bmp_and_utf16_word_spans(tmp_path: Path) -> None:
    f = tmp_path / "a.py"
    # edit columns are UTF-8 bytes like everywhere in core (the LSP layer converts): "ż" is 2
    # bytes, the emoji 4, so "foo" starts at byte 7
    text = "ż😀 foo\n"
    _, (pv,) = previews(plan_of(doc_edit(f, (r(0, 7, 0, 10), "bar"))), {f: text})
    assert pv.new_text == "ż😀 bar\n"
    assert pv.first is not None and pv.first.new is not None
    # word spans are UTF-16 offsets too (the page indexes JavaScript strings)
    assert pv.first.new.spans == ((4, 3),)  # ż 1 + emoji 2 + space 1


def test_several_batches_in_one_file_apply_in_order(tmp_path: Path) -> None:
    f = tmp_path / "a.py"
    plan = plan_of(
        doc_edit(f, (r(0, 0, 0, 3), "abcd")),  # "foo" -> "abcd"
        doc_edit(f, (r(0, 4, 0, 4), "!")),  # refers to the text the first batch made
    )
    _, (pv,) = previews(plan, {f: "foo\n"})
    assert pv.new_text == "abcd!\n"


def test_overlapping_edits_and_missing_text_are_refused(tmp_path: Path) -> None:
    f = tmp_path / "a.py"
    plan = plan_of(doc_edit(f, (r(0, 0, 0, 3), "x"), (r(0, 2, 0, 3), "y")))
    targets = W.file_targets(plan)
    with pytest.raises(W.EditRefused, match=r"a\.py"):
        P.build_previews(targets, {targets[0].key: "abcdef\n"})
    with pytest.raises(W.EditRefused, match="not available"):
        P.build_previews(targets, {})


def test_no_op_edit_has_no_first_change(tmp_path: Path) -> None:
    f = tmp_path / "a.py"
    _, (pv,) = previews(plan_of(doc_edit(f, (r(0, 0, 0, 1), "a"))), {f: "abc\n"})
    assert pv.first is None and pv.changed_lines == 0 and not pv.expandable


def test_fingerprint_follows_the_input_text_only(tmp_path: Path) -> None:
    f = tmp_path / "a.py"
    plan = plan_of(doc_edit(f, (r(0, 0, 0, 1), "x")))
    _, (a,) = previews(plan, {f: "abc\n"})
    _, (b,) = previews(plan, {f: "abc\n"})
    _, (c,) = previews(plan, {f: "abd\n"})
    assert a.fingerprint == b.fingerprint == P.fingerprint("abc\n")
    assert a.fingerprint != c.fingerprint  # a stale preview is detected by comparing these
    assert P.fingerprint("é😀") == P.fingerprint("é😀")


def test_select_keeps_only_checked_files(tmp_path: Path) -> None:
    a, b, c = (tmp_path / n for n in ("a.py", "b.py", "c.py"))
    plan = plan_of(
        doc_edit(a, (r(0, 0, 0, 0), "1")),
        doc_edit(b, (r(0, 0, 0, 0), "2")),
        doc_edit(c, (r(0, 0, 0, 0), "3")),
        doc_edit(a, (r(0, 0, 0, 0), "4")),  # a second TextDocumentEdit of a
    )
    keys = {W.path_key(a), W.path_key(c)}
    chosen = P.select(plan, keys)
    got = W.file_targets(chosen)
    assert [t.path.name for t in got] == ["a.py", "c.py"]
    assert len(got[0].batches) == 2  # all of a's edits stay
    assert P.select(plan, set()).operations == ()
    assert W.file_targets(P.select(plan, {W.path_key(b)}))[0].path.name == "b.py"
    assert len(plan.operations) == 4  # the original plan is untouched


def test_select_keeps_annotations(tmp_path: Path) -> None:
    a = tmp_path / "a.py"
    plan = plan_workspace_edit(
        {
            "documentChanges": [
                {
                    "textDocument": {"uri": path_to_uri(a), "version": None},
                    "edits": [{"range": r(0, 0, 0, 0), "newText": "x", "annotationId": "n"}],
                }
            ],
            "changeAnnotations": {"n": {"label": "L", "needsConfirmation": True}},
        }
    )
    assert P.select(plan, {W.path_key(a)}).annotations == plan.annotations


def test_wire_form_is_json_and_expands_on_demand(tmp_path: Path) -> None:
    a, b = tmp_path / "src" / "a.py", tmp_path / "b.py"
    text_a = "\n".join(f"v{i} = foo" for i in range(10)) + "\n"
    plan = plan_of(
        doc_edit(a, (r(1, 5, 1, 8), "bar"), (r(8, 5, 8, 8), "bar")),
        doc_edit(b, (r(0, 0, 0, 1), "X")),
    )
    _, pvs = previews(plan, {a: text_a, b: "abc\n"})
    wire = P.to_wire(pvs, tmp_path)
    json.dumps(wire)  # JSON-able
    assert [w["path"] for w in wire] == [str(Path("src") / "a.py"), "b.py"]
    assert wire[0]["count"] == 2 and wire[0]["expandable"] is True
    assert wire[0]["first"]["old"] == {"line": 2, "text": "v1 = foo", "spans": [[5, 3]]}
    assert wire[1]["expandable"] is False
    assert "diff" not in wire[0]
    opened = P.to_wire(pvs, tmp_path, expanded={pvs[0].key})
    assert "rows" in opened[0]["diff"] and "diff" not in opened[1]
    json.dumps(opened)
    outside = P.to_wire(pvs, tmp_path / "elsewhere")
    assert outside[1]["path"] == str(b)  # not inside the root: the full path


def test_empty_file(tmp_path: Path) -> None:
    f = tmp_path / "a.py"
    _, (pv,) = previews(plan_of(doc_edit(f, (r(0, 0, 0, 0), "hello\n"))), {f: ""})
    assert pv.new_text == "hello\n" and pv.changed_lines == 1
    assert pv.first is not None and pv.first.old is None
    assert pv.first.new is not None and pv.first.new.text == "hello"


def test_file_without_trailing_newline(tmp_path: Path) -> None:
    f = tmp_path / "a.py"
    _, (pv,) = previews(plan_of(doc_edit(f, (r(1, 0, 1, 3), "xyz"))), {f: "a\nbcd"})
    assert pv.new_text == "a\nxyz"
    assert pv.first is not None and pv.first.no_eol and not pv.first.eol_changed


def test_eol_only_change_is_flagged(tmp_path: Path) -> None:
    f = tmp_path / "a.py"
    # "a" -> "a\n": the same text, a final line break added
    _, (pv,) = previews(plan_of(doc_edit(f, (r(0, 1, 0, 1), "\n"))), {f: "a"})
    assert pv.new_text == "a\n" and pv.changed_lines == 1
    assert pv.first is not None and pv.first.no_eol
    assert pv.first.old is not None and pv.first.new is not None
    assert pv.first.old.text == pv.first.new.text == "a"
    # CRLF -> LF on one line: only the line ending changed
    _, (crlf,) = previews(plan_of(doc_edit(f, (r(0, 1, 0, 3), "\n"))), {f: "a\r\nb\r\n"})
    assert crlf.first is not None and crlf.first.eol_changed
    assert crlf.first.old is not None and crlf.first.old.spans == ()
    wire = P.to_wire([crlf])[0]["first"]
    assert wire["eolChanged"] is True and wire["noEol"] is False


def test_select_ignores_keys_not_in_the_plan(tmp_path: Path) -> None:
    a = tmp_path / "a.py"
    plan = plan_of(doc_edit(a, (r(0, 0, 0, 0), "1")))
    assert len(P.select(plan, {"no-such-key", W.path_key(a)}).operations) == 1
    assert P.select(plan, {"no-such-key"}).operations == ()
