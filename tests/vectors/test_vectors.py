"""Language-neutral test vectors (``tests/vectors/<area>/<name>.json``, schema in
``tests/vectors/README.md``): one pytest case per vector case. ``ADAPTERS`` maps
``"<area>/<name>"`` (or just ``"<area>"`` for every file of the area) to a small function
that calls the real code with the case's ``input`` and returns plain JSON values, compared
with ``expected``. The files are plain JSON, so any other tool can run them too."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).parent
type Adapter = Callable[[dict[str, Any]], Any]


# ------------------------------------------------------------------------------ adapters


def _patch_line(pl: Any) -> dict[str, Any] | None:
    if pl is None:
        return None
    return {
        "file": pl.file,
        "hunk": pl.hunk,
        "kind": pl.kind,
        "side": pl.side,
        "line": pl.line,
        "old_line": pl.old_line,
        "new_line": pl.new_line,
        "text": pl.text,
    }


def patch_lines_map(inp: dict[str, Any]) -> Any:
    from untitled3000.core.patch_lines import parse_patch_text

    m = parse_patch_text(inp["text"])
    return {
        "files": [{"old_path": f.old_path, "new_path": f.new_path} for f in m.files],
        "rows": [_patch_line(pl) for pl in m.rows],
    }


def patch_lines_selection(inp: dict[str, Any]) -> Any:
    from untitled3000.core.patch_lines import RangeError, parse_patch_text

    m = parse_patch_text(inp["text"])
    try:
        r = m.selection(inp["first_row"], inp["last_row"])
    except RangeError as e:
        return {"error": e.code}
    return {
        "start_row": r.start.row,
        "end_row": r.end.row,
        "start": _patch_line(r.start),
        "end": _patch_line(r.end),
    }


def patch_lines_find(inp: dict[str, Any]) -> Any:
    from untitled3000.core.patch_lines import parse_patch_text

    pl = parse_patch_text(inp["text"]).find(inp["file"], inp["side"], inp["line"])
    return {"row": pl.row if pl is not None else None}


ADAPTERS: dict[str, Adapter] = {
    "patch_lines/map": patch_lines_map,
    "patch_lines/selection": patch_lines_selection,
    "patch_lines/find": patch_lines_find,
}


# ------------------------------------------------------------------------------ loader


def _adapter(area: str, name: str) -> Adapter | None:
    return ADAPTERS.get(f"{area}/{name}") or ADAPTERS.get(area)


def _load() -> list[Any]:
    params: list[Any] = []
    for path in sorted(ROOT.glob("*/*.json")):
        area, name = path.parent.name, path.stem
        doc = json.loads(path.read_text(encoding="utf-8"))
        for case in doc["cases"]:
            params.append(pytest.param(area, name, case, id=f"{area}/{name}/{case['id']}"))
    return params


@pytest.mark.parametrize(("area", "name", "case"), _load())
def test_vector(area: str, name: str, case: dict[str, Any]) -> None:
    adapter = _adapter(area, name)
    assert adapter is not None, f"no adapter for {area}/{name} (tests/vectors/test_vectors.py)"
    assert adapter(case["input"]) == case["expected"]


def test_vector_files_are_well_formed() -> None:
    """Every file: the schema's keys, unique case ids, an adapter, plain JSON only."""
    files = sorted(ROOT.glob("*/*.json"))
    assert files

    def not_plain(c: str) -> Any:
        raise AssertionError(f"{c} is not plain JSON")

    for path in files:
        doc = json.loads(path.read_text(encoding="utf-8"), parse_constant=not_plain)
        assert isinstance(doc.get("description"), str) and doc["description"], path
        cases = doc.get("cases")
        assert isinstance(cases, list) and cases, path
        ids = [c.get("id") for c in cases]
        assert all(isinstance(i, str) and i for i in ids), path
        assert len(set(ids)) == len(ids), f"{path}: duplicate case ids"
        for c in cases:
            assert {"id", "input", "expected"} <= c.keys(), f"{path}: {c.get('id')}"
            assert set(c) <= {"id", "description", "input", "expected"}, f"{path}: {c['id']}"
        assert _adapter(path.parent.name, path.stem) is not None, path
