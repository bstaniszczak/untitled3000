from __future__ import annotations

import pytest

from untitled3000.core import history_policy as hp
from untitled3000.core.history_policy import HistoryLimits, Row
from untitled3000.platform import IS_WINDOWS

DAY = 86_400_000
NOW = 100 * DAY


def test_limits_from_settings_defaults_and_types() -> None:
    d = HistoryLimits()
    assert d.enabled and d.max_days == 30 and d.max_total_bytes == 500 * 1024 * 1024
    assert d.max_file_bytes == 2048 * 1024 and ".git/" in d.exclude

    values = {
        "history.enabled": False,
        "history.max_days": 7,
        "history.max_total_mb": 1.5,
        "history.max_file_kb": "big",  # wrong type -> default
        "history.exclude": ["a/", 5, "*.log"],
    }
    lim = HistoryLimits.from_settings(lambda k, default: values.get(k, default))
    assert lim.enabled is False and lim.max_days == 7
    assert lim.max_total_bytes == int(1.5 * 1024 * 1024)
    assert lim.max_file_bytes == d.max_file_bytes
    assert lim.exclude == ("a/", "*.log")
    # missing / negative values
    lim2 = HistoryLimits.from_settings(
        lambda k, default: -5 if k == "history.max_days" else default
    )
    assert lim2.max_days == 0


def test_project_id_stable_and_noproject() -> None:
    assert hp.project_id(None) == "_noproject"
    a = hp.project_id("C:/work/proj" if IS_WINDOWS else "/work/proj")
    assert len(a) == 16
    assert a == hp.project_id("C:\\work\\proj\\" if IS_WINDOWS else "/work/proj/")
    assert a != hp.project_id("C:/work/other" if IS_WINDOWS else "/work/other")


@pytest.mark.skipif(not IS_WINDOWS, reason="case-insensitive paths")
def test_project_id_and_key_fold_case_on_windows() -> None:
    assert hp.project_id("C:\\Work\\Proj") == hp.project_id("c:\\work\\PROJ")
    assert hp.store_key("C:\\Work\\A.txt") == hp.store_key("c:\\work\\a.TXT")


@pytest.mark.skipif(not IS_WINDOWS, reason="WSL spellings are Windows paths")
def test_project_id_unifies_wsl_spellings() -> None:
    a = hp.project_id("\\\\wsl$\\Ubuntu\\home\\me\\p")
    assert a == hp.project_id("//wsl.localhost/Ubuntu/home/me/p/")
    assert a == hp.project_id("\\\\?\\UNC\\wsl$\\Ubuntu\\home\\me\\p")


def test_project_for_picks_deepest_root() -> None:
    base = "C:\\w" if IS_WINDOWS else "/w"
    sep = "\\" if IS_WINDOWS else "/"
    outer, inner = base + sep + "a", base + sep + "a" + sep + "b"
    got = hp.project_for(inner + sep + "x.py", [outer, inner])
    assert got is not None and got.endswith("b")
    assert hp.project_for(base + sep + "z" + sep + "x.py", [outer, inner]) is None
    assert hp.project_for(outer + "x" + sep + "f", [outer]) is None  # /ab is not under /a


def test_looks_binary() -> None:
    assert hp.looks_binary(b"abc\x00def")
    assert not hp.looks_binary(b"plain text\n")
    assert not hp.looks_binary(b"x" * 9000 + b"\x00")  # NUL beyond the first block
    utf16 = "hi".encode("utf-16-le")
    assert hp.looks_binary(utf16)
    assert not hp.looks_binary(utf16, "UTF-16-LE")
    assert not hp.looks_binary(b"\xff\xfe" + utf16)  # BOM


def test_skip_reason() -> None:
    lim = HistoryLimits(max_file_bytes=10)
    spec = hp.compile_exclude(lim.exclude)
    assert hp.skip_reason(lim, rel="a.py", data=b"x", spec=spec) is None
    assert hp.skip_reason(lim, rel="node_modules/x/a.js", data=b"x", spec=spec) == "excluded"
    assert hp.skip_reason(lim, rel="a/.git/config", data=b"x", spec=spec) == "excluded"
    assert hp.skip_reason(lim, rel="a.py", data=b"x" * 11, spec=spec) == "too_big"
    assert hp.skip_reason(lim, rel="a.py", data=b"\x00", spec=spec) == "binary"
    off = HistoryLimits(enabled=False)
    assert hp.skip_reason(off, rel="a.py", data=b"x") == "disabled"
    assert hp.skip_reason(lim, rel="x.log", data=b"x", spec=hp.compile_exclude(["*.log"])) == (
        "excluded"
    )


def test_relative_for_match() -> None:
    assert hp.relative_for_match("/p/a/b.py", "/p") == "a/b.py"
    assert hp.relative_for_match("/q/node_modules/x.js", None) == "q/node_modules/x.js"
    assert hp.relative_for_match("C:\\q\\x.js", None) == "q/x.js"


def test_count_lines() -> None:
    assert hp.count_lines(b"") == 0
    assert hp.count_lines(b"a") == 1
    assert hp.count_lines(b"a\n") == 1
    assert hp.count_lines(b"a\nb") == 2
    assert hp.count_lines(b"a\r\nb\r\n") == 2


def _row(i: int, key: str, age_days: float, blob: str | None = None, stored: int = 10) -> Row:
    return Row(i, key, int(NOW - age_days * DAY), blob or f"b{i}", stored)


def test_prune_by_age_keeps_newest_of_each_file() -> None:
    rows = [
        _row(1, "a", 60),
        _row(2, "a", 50),  # newest of a, but old: kept
        _row(3, "b", 40),
        _row(4, "b", 1),
        _row(5, "c", 29),
    ]
    assert sorted(hp.prune_plan(rows, now_ms=NOW, max_days=30, max_total_bytes=10**9)) == [1, 3]
    assert hp.prune_plan(rows, now_ms=NOW, max_days=0, max_total_bytes=10**9) == []


def test_prune_by_size_oldest_first_never_newest() -> None:
    rows = [
        _row(1, "a", 5, stored=100),
        _row(2, "a", 4, stored=100),
        _row(3, "b", 3, stored=100),
        _row(4, "a", 2, stored=100),
    ]
    # total 400, limit 250: drop oldest (1) -> 300, next (2) -> 200
    assert hp.prune_plan(rows, now_ms=NOW, max_days=0, max_total_bytes=250) == [1, 2]
    # limit 0: everything except the newest of each file (4 and 3)
    assert sorted(hp.prune_plan(rows, now_ms=NOW, max_days=0, max_total_bytes=0)) == [1, 2]


def test_prune_shared_blob_frees_bytes_only_with_last_reference() -> None:
    rows = [
        _row(1, "a", 5, blob="same", stored=100),
        _row(2, "b", 4, blob="same", stored=100),
        _row(3, "a", 3, blob="other", stored=100),
        _row(4, "b", 2, blob="same", stored=100),
    ]
    # distinct blobs: same(100) + other(100) = 200. Dropping 1 frees nothing; 2 frees nothing;
    # 3 is the newest of... no: newest of a is 3, of b is 4 -> both protected
    plan = hp.prune_plan(rows, now_ms=NOW, max_days=0, max_total_bytes=150)
    assert plan == [1, 2]  # still over, nothing else droppable


def test_prune_age_then_size_order() -> None:
    rows = [_row(1, "a", 40, stored=50), _row(2, "a", 20, stored=50), _row(3, "a", 1, stored=50)]
    assert hp.prune_plan(rows, now_ms=NOW, max_days=30, max_total_bytes=60) == [1, 2]
