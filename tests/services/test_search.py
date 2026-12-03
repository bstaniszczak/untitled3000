from __future__ import annotations

import asyncio
import base64
import itertools
import json
import sys
import threading
import time
from collections.abc import Sequence
from pathlib import Path

import pytest

from untitled3000.core.textfile import system_encoding
from untitled3000.services.search import (
    LineMatch,
    SearchError,
    SearchQuery,
    SearchScope,
    SearchSummary,
    find_in_files,
)
from untitled3000.services.search.model import (
    MAX_PREVIEW_CHARS,
    char_offsets,
    make_line,
    normalize_globs,
)
from untitled3000.services.search.rg import RgJsonParser, rg_search_argv


def write(root: Path, rel: str, data: str | bytes) -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data.encode() if isinstance(data, str) else data)
    return p


@pytest.fixture(params=["rg", "python"])
def rg(request: pytest.FixtureRequest) -> str | None:
    if request.param == "python":
        return None
    return request.getfixturevalue("rg_exe")


@pytest.fixture
def proj(tmp_path: Path) -> Path:
    root = tmp_path / "proj"
    write(root, "src/a.py", "def hello():\n    return 'Hello world'\n# HELLO\n")
    write(root, "src/b.txt", "nothing here\nhello again\n")
    write(root, "src/sub/c.py", "x = hello_world\nhelloish = 1\n")
    write(root, "build/gen.py", "hello from build\n")
    write(root, "src/ignored.py", "hello ignored\n")
    write(root, ".git/HEAD", "hello git\n")
    write(root, "node_modules/m.js", "hello module\n")
    write(root, ".gitignore", "build/\nignored.py\n")
    return root


def run(
    query: SearchQuery,
    scopes: Sequence[SearchScope],
    rg: str | None,
) -> tuple[list[LineMatch], SearchSummary, list[int]]:
    out: list[LineMatch] = []
    threads: list[int] = []

    async def main() -> SearchSummary:
        def cb(batch: list[LineMatch]) -> None:
            threads.append(threading.get_ident())
            out.extend(batch)

        s = await find_in_files(query, scopes, rg_path=rg, on_batch=cb)
        threads.append(threading.get_ident())  # the loop thread, for comparison
        return s

    summary = asyncio.run(main())
    return out, summary, threads


def key(results: list[LineMatch]) -> list[tuple[str, int, list[tuple[int, int]]]]:
    return sorted((r.rel, r.line, [(s.start, s.end) for s in r.submatches]) for r in results)


def test_literal_case_insensitive(proj: Path, rg: str | None) -> None:
    scope = SearchScope.for_root(proj, ["node_modules"])
    res, summary, threads = run(SearchQuery("hello"), [scope], rg)
    assert key(res) == [
        ("src/a.py", 1, [(4, 9)]),
        ("src/a.py", 2, [(12, 17)]),
        ("src/a.py", 3, [(2, 7)]),
        ("src/b.txt", 2, [(0, 5)]),
        ("src/sub/c.py", 1, [(4, 9)]),
        ("src/sub/c.py", 2, [(0, 5)]),
    ]
    assert summary.backend == ("rg" if rg else "python")
    assert summary.lines_matched == 6
    assert summary.files_matched == 3
    assert summary.submatches == 6
    assert not summary.truncated
    assert summary.files_searched is not None and summary.files_searched >= 3
    assert len(set(threads)) == 1  # batches delivered on the loop thread
    r = next(r for r in res if r.rel == "src/a.py" and r.line == 2)
    assert r.text == "    return 'Hello world'"
    assert Path(r.path) == proj / "src" / "a.py"


def test_case_sensitive_and_whole_word(proj: Path, rg: str | None) -> None:
    scope = SearchScope.for_root(proj, ["node_modules"])
    res, _, _ = run(SearchQuery("HELLO", case_sensitive=True), [scope], rg)
    assert key(res) == [("src/a.py", 3, [(2, 7)])]
    res, _, _ = run(SearchQuery("hello", whole_word=True), [scope], rg)
    assert [(r.rel, r.line) for r in sorted(res, key=lambda r: (r.rel, r.line))] == [
        ("src/a.py", 1),
        ("src/a.py", 2),
        ("src/a.py", 3),
        ("src/b.txt", 2),
    ]


def test_regex(proj: Path, rg: str | None) -> None:
    scope = SearchScope.for_root(proj, ["node_modules"])
    res, _, _ = run(SearchQuery(r"hello\w+", regex=True), [scope], rg)
    assert key(res) == [("src/sub/c.py", 1, [(4, 15)]), ("src/sub/c.py", 2, [(0, 8)])]


def test_invalid_regex_raises(proj: Path, rg: str | None) -> None:
    with pytest.raises(SearchError):
        run(SearchQuery("a(", regex=True), [SearchScope.for_root(proj)], rg)
    with pytest.raises(SearchError):
        run(SearchQuery(""), [SearchScope.for_root(proj)], rg)


def test_literal_with_regex_chars(tmp_path: Path, rg: str | None) -> None:
    write(tmp_path, "f.txt", "a(b) [x] -e\n")
    scope = SearchScope.for_root(tmp_path)
    assert key(run(SearchQuery("a(b)"), [scope], rg)[0]) == [("f.txt", 1, [(0, 4)])]
    assert key(run(SearchQuery("-e"), [scope], rg)[0]) == [("f.txt", 1, [(9, 11)])]


def test_include_exclude_globs(proj: Path, rg: str | None) -> None:
    scope = SearchScope.for_root(proj, ["node_modules"])
    res, _, _ = run(SearchQuery("hello", include=("*.py",)), [scope], rg)
    # the include must not re-include the gitignored src/ignored.py (rg quirk)
    assert sorted({r.rel for r in res}) == ["src/a.py", "src/sub/c.py"]
    res, _, _ = run(SearchQuery("hello", include=("src/sub/",)), [scope], rg)
    assert sorted({r.rel for r in res}) == ["src/sub/c.py"]
    res, _, _ = run(SearchQuery("hello", exclude=("sub", "*.txt")), [scope], rg)
    assert sorted({r.rel for r in res}) == ["src/a.py"]
    res, _, _ = run(SearchQuery("hello", include=("*.py",), exclude=("a.py",)), [scope], rg)
    assert sorted({r.rel for r in res}) == ["src/sub/c.py"]


def test_editor_local_state_is_never_searched(tmp_path: Path, rg: str | None) -> None:
    # .untitled/local holds the editor's session and plugin storage: no search hits there,
    # not even with an include glob that names it, while project.json still is searched
    root = tmp_path / "p"
    write(root, "a.txt", "needle\n")
    write(root, ".untitled/project.json", '{"name": "needle"}\n')
    write(root, ".untitled/local/session.json", '{"needle": 1}\n')
    write(root, ".untitled/local/plugin-storage/x.json", '{"needle": 2}\n')
    write(root, "sub/.untitled/local/session.json", '{"needle": 3}\n')
    scope = SearchScope.for_root(root, [])
    res, _, _ = run(SearchQuery("needle"), [scope], rg)
    assert sorted({r.rel for r in res}) == [".untitled/project.json", "a.txt"]
    res, _, _ = run(SearchQuery("needle", include=("*.json",)), [scope], rg)
    assert sorted({r.rel for r in res}) == [".untitled/project.json"]


def test_binary_and_large_files_skipped(tmp_path: Path, rg: str | None) -> None:
    write(tmp_path, "bin.dat", b"hello\x00\x01\x02")
    write(tmp_path, "big.txt", "hello\n" + "x" * 5000)
    write(tmp_path, "small.txt", "hello\n")
    scope = SearchScope.for_root(tmp_path)
    res, _, _ = run(SearchQuery("hello", max_filesize=1000), [scope], rg)
    assert [r.rel for r in res] == ["small.txt"]


def test_utf8_offsets(tmp_path: Path, rg: str | None) -> None:
    write(tmp_path, "pl.txt", "zażółć hello 🎉 hello\n")
    res, _, _ = run(SearchQuery("hello"), [SearchScope.for_root(tmp_path)], rg)
    (r,) = res
    s1, s2 = r.submatches
    assert (s1.start, s1.end, s1.byte_start, s1.byte_end) == (7, 12, 11, 16)
    assert r.text[s2.start : s2.end] == "hello"
    assert s2.byte_start == len("zażółć hello 🎉 ".encode())
    assert r.text == "zażółć hello 🎉 hello"


def test_non_utf8_line(tmp_path: Path, rg: str | None) -> None:
    raw = b"z\xf3 hello\n"  # 'zó hello' in cp1250/cp1252/latin-1; invalid UTF-8
    write(tmp_path, "legacy.txt", raw)
    res, _, _ = run(SearchQuery("hello"), [SearchScope.for_root(tmp_path)], rg)
    (r,) = res
    expected = raw[:-1].decode(system_encoding(), "replace")
    assert r.text == expected
    (s,) = r.submatches
    assert r.text[s.start : s.end] == "hello"
    assert s.byte_start == len(expected[: s.start].encode())


def test_crlf_and_dollar(tmp_path: Path, rg: str | None) -> None:
    write(tmp_path, "crlf.txt", b"end\r\nmiddle end x\r\nend\r\n")
    res, _, _ = run(SearchQuery("end$", regex=True), [SearchScope.for_root(tmp_path)], rg)
    assert [(r.line, r.text) for r in sorted(res, key=lambda r: r.line)] == [
        (1, "end"),
        (3, "end"),
    ]
    res, _, _ = run(SearchQuery("^end", regex=True), [SearchScope.for_root(tmp_path)], rg)
    assert sorted(r.line for r in res) == [1, 3]


def test_max_results_truncates(tmp_path: Path, rg: str | None) -> None:
    write(tmp_path, "many.txt", "".join(f"hit {i}\n" for i in range(500)))
    write(tmp_path, "more.txt", "hit\n" * 10)
    res, summary, _ = run(SearchQuery("hit", max_results=10), [SearchScope.for_root(tmp_path)], rg)
    assert len(res) == 10
    assert summary.truncated
    assert summary.lines_matched == 10


def test_context_lines(tmp_path: Path, rg: str | None) -> None:
    write(tmp_path, "c.txt", "l1\nl2\nhit3\nl4\nl5\nl6\nhit7\nhit8\nl9\n")
    res, summary, _ = run(SearchQuery("hit", context=1), [SearchScope.for_root(tmp_path)], rg)
    got = [(r.line, r.is_context) for r in res]
    assert got == [
        (2, True),
        (3, False),
        (4, True),
        (6, True),
        (7, False),
        (8, False),
        (9, True),
    ]
    assert summary.lines_matched == 3


def test_long_line_preview(tmp_path: Path, rg: str | None) -> None:
    line = "x" * 50_000 + "needle" + "y" * 50_000
    write(tmp_path, "min.js", line + "\n")
    res, _, _ = run(SearchQuery("needle"), [SearchScope.for_root(tmp_path)], rg)
    (r,) = res
    (s,) = r.submatches
    assert s.start == 50_000
    assert len(r.text) == MAX_PREVIEW_CHARS
    assert r.text[s.start - r.text_offset : s.end - r.text_offset] == "needle"


def test_multiple_scopes_share_limit(tmp_path: Path, rg: str | None) -> None:
    a, b = tmp_path / "a", tmp_path / "b"
    write(a, "f.txt", "hit\nhit\n")
    write(b, "g.txt", "hit\nhit\nhit\n")
    scopes = [SearchScope.for_root(a), SearchScope.for_root(b)]
    res, summary, _ = run(SearchQuery("hit"), scopes, rg)
    assert (
        sorted((Path(r.root).name, r.rel) for r in res)
        == [("a", "f.txt")] * 2 + [("b", "g.txt")] * 3
    )
    assert summary.files_matched == 2
    res, summary, _ = run(SearchQuery("hit", max_results=3), scopes, rg)
    assert len(res) == 3 and summary.truncated


def test_no_matches(proj: Path, rg: str | None) -> None:
    res, summary, _ = run(SearchQuery("zzz-not-there"), [SearchScope.for_root(proj)], rg)
    assert res == []
    assert summary.lines_matched == 0 and not summary.truncated


def test_cancel_stops_delivery(tmp_path: Path, rg: str | None) -> None:
    for i in range(300):
        write(tmp_path, f"d{i % 10}/f{i}.txt", "hit\n" * 200)
    scope = SearchScope.for_root(tmp_path)
    got: list[int] = []

    async def main() -> None:
        task = asyncio.create_task(
            find_in_files(
                SearchQuery("hit", max_results=0),
                [scope],
                rg_path=rg,
                on_batch=lambda b: got.append(len(b)),
                batch_size=10,
            )
        )
        while not got:
            await asyncio.sleep(0.001)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        n = len(got)
        await asyncio.sleep(0.3)
        assert len(got) == n  # nothing delivered after cancellation

    asyncio.run(main())
    assert sum(got) < 300 * 200


def test_python_fallback_uses_index_files(proj: Path) -> None:
    base = SearchScope.for_root(proj)
    scope = SearchScope(base.root, base.rules, files=["src/b.txt"])
    res, _, _ = run(SearchQuery("hello"), [scope], None)
    assert {r.rel for r in res} == {"src/b.txt"}


def test_missing_rg_falls_back(proj: Path, tmp_path: Path) -> None:
    res, summary, _ = run(
        SearchQuery("again"), [SearchScope.for_root(proj)], str(tmp_path / "nope.exe")
    )
    assert summary.backend == "python"
    assert [r.rel for r in res] == ["src/b.txt"]


# -- rg JSON parsing (no rg needed) -----------------------------------------------------------


def _msg(kind: str, data: dict[str, object]) -> bytes:
    return json.dumps({"type": kind, "data": data}).encode()


def test_parser_handles_text_bytes_and_backslashes(tmp_path: Path) -> None:
    scope = SearchScope.for_root(tmp_path)
    p = RgJsonParser(scope, SearchQuery("x"))
    assert p.feed(_msg("begin", {"path": {"text": "a\\b.txt"}})) is None
    lm = p.feed(
        _msg(
            "match",
            {
                "path": {"text": "src\\sub\\ż.txt"},
                "lines": {"text": "ąx x\r\n"},
                "line_number": 7,
                "submatches": [{"match": {"text": "x"}, "start": 2, "end": 3}],
            },
        )
    )
    assert lm is not None

    assert lm.rel == ("src/sub/ż.txt" if sys.platform == "win32" else "src\\sub\\ż.txt")
    assert (lm.line, lm.text) == (7, "ąx x")
    assert [(s.start, s.end, s.byte_start, s.byte_end) for s in lm.submatches] == [(1, 2, 2, 3)]
    raw = "zó y".encode("cp1250")
    lm = p.feed(
        _msg(
            "match",
            {
                "path": {"bytes": base64.b64encode(b"./odd.txt").decode()},
                "lines": {"bytes": base64.b64encode(raw + b"\n").decode()},
                "line_number": 1,
                "submatches": [{"match": {"text": "y"}, "start": 3, "end": 4}],
            },
        )
    )
    assert lm is not None and lm.rel == "odd.txt"
    (s,) = lm.submatches
    assert lm.text[s.start : s.end] == "y"
    assert p.feed(_msg("summary", {"stats": {"searches": 3}})) is None
    assert p.stats == {"searches": 3}
    assert p.feed(b"") is None


def test_rg_argv_order_and_flags(tmp_path: Path) -> None:
    scope = SearchScope.for_root(tmp_path, ["node_modules"])
    q = SearchQuery("-x", regex=False, whole_word=True, include=("*.py",), exclude=("t/",))
    argv = rg_search_argv("rg", q, scope)
    assert argv[-2:] == ["--regexp", "-x"]
    assert "--fixed-strings" in argv and "--word-regexp" in argv and "--ignore-case" in argv
    globs = [argv[i + 1] for i, a in enumerate(argv) if a == "--glob"]
    assert globs[0] == "*.py"
    assert globs[1] == "!t/**"
    assert globs[-1] == "!node_modules"  # project excludes come last (win)


def test_normalize_globs() -> None:
    assert normalize_globs([" src/ ", "", "a\\b", "*.py"]) == ("src/**", "a/b", "*.py")


# -- byte ↔ char offsets (one pass) ----------------------------------------------------------


def test_char_offsets_match_decoding_each_prefix() -> None:
    import random

    rnd = random.Random(3)
    pieces = ["a", " ", "ż", "€", "𝄞", "\t"]
    for _ in range(200):
        text = "".join(rnd.choice(pieces) for _ in range(rnd.randint(0, 30)))
        raw = text.encode()
        offsets = [rnd.randint(0, len(raw) + 2) for _ in range(rnd.randint(0, 8))]
        want = {b: len(raw[:b].decode("utf-8", "replace")) for b in offsets}
        assert char_offsets(raw, offsets) == want, (text, offsets)  # mid-character included
        chars = [rnd.randint(0, len(text)) for _ in range(6)]
        spans = sorted((min(a, b), max(a, b)) for a, b in itertools.pairwise(chars))
        lm = make_line("r", "f", 1, text, spans)
        assert [(s.byte_start, s.byte_end) for s in lm.submatches] == [
            (len(text[:s].encode()), len(text[:e].encode())) for s, e in spans
        ]
    raw = "zó ąy".encode("cp1250")
    assert char_offsets(raw, [3, 5], "cp1250") == {3: 3, 5: 5}


def _minified(chars: int) -> bytes:
    text = "ż" + "ab," * (chars // 3)
    start = len("ż".encode())
    subs = [
        {"match": {"text": "b"}, "start": p + 1, "end": p + 2}
        for p in range(start, len(text.encode()) - 2, 3)
    ]
    return _msg(
        "match",
        {
            "path": {"text": "min.js"},
            "lines": {"text": text + "\n"},
            "line_number": 1,
            "submatches": subs,
        },
    )


def test_speed_long_line_with_many_matches(tmp_path: Path) -> None:
    # a minified file: one 400 kB line, one non-ASCII character, 133 333 matches (took 45 s)
    p = RgJsonParser(SearchScope.for_root(tmp_path), SearchQuery("b"))
    line = _minified(400_000)
    t0 = time.perf_counter()
    lm = p.feed(line)
    elapsed = time.perf_counter() - t0
    assert lm is not None and len(lm.submatches) == 133_333
    last = lm.submatches[-1]
    assert (last.start, last.byte_start) == (1 + 3 * 133_332 + 1, 2 + 3 * 133_332 + 1)
    assert elapsed < 3.0, f"{elapsed:.2f} s"


# -- a chatty rg (D-37) -----------------------------------------------------------------------
_CHATTY = r"""
import json, sys
sys.stderr.write("rg: permission denied\n" * 100_000)  # ~2 MB: far more than a pipe holds
sys.stderr.flush()
data = {"path": {"text": "a.txt"}, "lines": {"text": "needle\n"}, "line_number": 1,
        "submatches": [{"match": {"text": "needle"}, "start": 0, "end": 6}]}
print(json.dumps({"type": "match", "data": data}))
print(json.dumps({"type": "summary", "data": {"stats": {"searches": 1}}}))
sys.exit(2)
"""


def test_rg_with_lots_of_stderr_does_not_hang(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from untitled3000.services.search import rg as rg_mod

    search = [sys.executable, "-I", "-c", _CHATTY]
    listing = [sys.executable, "-I", "-c", _CHATTY.split("data =")[0] + "print('a.txt')"]
    monkeypatch.setattr(rg_mod, "rg_search_argv", lambda *a: search)
    monkeypatch.setattr(rg_mod, "rg_files_argv", lambda *a, **k: listing)
    scope = SearchScope.for_root(tmp_path)
    found: list[LineMatch] = []

    async def go() -> tuple[object, list[str], list[str]]:
        stats, errors, _ = await asyncio.wait_for(
            rg_mod.search_rg(
                "rg", scope, SearchQuery("needle"), lambda lm: found.append(lm) or True
            ),
            30,
        )
        files = await asyncio.wait_for(rg_mod.list_files_rg("rg", str(tmp_path), scope.rules), 30)
        return stats, errors, files

    stats, errors, files = asyncio.run(go())
    assert stats == {"searches": 1}
    assert [lm.text for lm in found] == ["needle"]
    assert errors and errors[0] == "rg: permission denied"
    assert files == ["a.txt"]
