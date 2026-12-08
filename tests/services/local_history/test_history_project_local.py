"""Local history in the project folder (``.untitled/local/history/``): routing, fallback,
merged reading, retention and a hostile store."""

from __future__ import annotations

import asyncio
import os
import sqlite3
import time
import zlib
from collections.abc import Awaitable
from pathlib import Path
from typing import Any

import pytest

from untitled3000.core import project_state as ps
from untitled3000.core.history_policy import HistoryLimits
from untitled3000.services.local_history import LocalHistory
from untitled3000.services.local_history import store as store_mod
from untitled3000.services.local_history.service import LOCAL_SUFFIX

DAY = 86_400_000


def run[T](coro: Awaitable[T]) -> T:
    async def main() -> T:
        return await coro

    return asyncio.run(main())


def local(_p: object) -> Any:
    return "local"


def remote(_p: object) -> Any:
    return "remote"


@pytest.fixture
def proj(tmp_path: Path) -> Path:
    p = tmp_path / "proj"
    p.mkdir()
    return p


@pytest.fixture
def data(tmp_path: Path) -> Path:
    return tmp_path / "data" / "history"


def state(tmp_path: Path, **kw: Any) -> ps.LocalState:
    kw.setdefault("path_class", local)
    return ps.LocalState(tmp_path / "data", **kw)


def make(
    data: Path, proj: Path, st: ps.LocalState | None, limits: HistoryLimits | None = None
) -> LocalHistory:
    kw: dict[str, Any] = {"limits": (lambda: limits)} if limits else {}
    return LocalHistory(data, roots=lambda: [proj], local_state=st, **kw)


def local_index(proj: Path) -> Path:
    return proj / ".untitled" / "local" / "history" / "index.db"


def test_eligible_project_keeps_history_in_its_folder(tmp_path: Path, proj: Path, data: Path):
    h = make(data, proj, state(tmp_path))
    f = proj / "a.py"
    sid = run(h.snapshot(f, b"one\n", "save", encoding_info={"encoding": "utf-8", "eol": "\n"}))
    assert sid is not None and sid.partition(":")[0].endswith(LOCAL_SUFFIX)
    assert local_index(proj).is_file()
    assert (proj / ".untitled" / "local" / ps.GITIGNORE).read_text(encoding="utf-8").count("*")
    assert (proj / ".untitled" / "local" / "history" / "blobs").is_dir()
    assert not data.exists()  # nothing in the data folder
    (e,) = run(h.timeline(f))
    assert e.id == sid and e.encoding_info == {"encoding": "utf-8", "eol": "\n"}
    assert run(h.read(sid)) == b"one\n"
    assert run(h.entry(sid)) == e


@pytest.mark.parametrize("case", ["remote", "no_state", "outside"])
def test_other_files_use_the_data_folder(tmp_path: Path, proj: Path, data: Path, case: str):
    f = proj / "a.py"
    st: ps.LocalState | None = state(tmp_path)
    if case == "remote":
        st = state(tmp_path, path_class=remote)
    elif case == "no_state":
        st = None
    elif case == "outside":
        f = tmp_path / "elsewhere" / "a.py"
    h = make(data, proj, st)
    assert run(h.snapshot(f, b"x\n", "save")) is not None
    assert not (proj / ".untitled").exists()
    assert (data / "_noproject" / "index.db").is_file() or any(data.glob("*/index.db"))


def test_no_project_window_uses_the_data_folder(tmp_path: Path, proj: Path, data: Path):
    h = LocalHistory(data, roots=lambda: [], local_state=state(tmp_path))
    assert run(h.snapshot(proj / "a.py", b"x\n", "save")) is not None
    assert (data / "_noproject" / "index.db").is_file()
    assert not (proj / ".untitled").exists()


def test_write_failure_falls_back_once(
    tmp_path: Path, proj: Path, data: Path, caplog: pytest.LogCaptureFixture
):
    (proj / ".untitled").mkdir()
    (proj / ".untitled" / "local").mkdir()
    (proj / ".untitled" / "local" / "history").write_text("a file, not a folder")  # blocks it
    h = make(data, proj, state(tmp_path))
    f = proj / "a.py"
    with caplog.at_level("WARNING"):
        sid = run(h.snapshot(f, b"one\n", "save"))
        sid2 = run(h.snapshot(f, b"two\n", "save"))
    assert sid and sid2 and not sid.partition(":")[0].endswith(LOCAL_SUFFIX)
    assert any(data.glob("*/index.db"))
    assert len([r for r in caplog.records if "cannot write the local state" in r.message]) == 1
    assert [e.reason for e in run(h.timeline(f))] == ["save", "save"]


def test_store_error_falls_back_and_keeps_the_version(tmp_path: Path, proj: Path, data: Path):
    h = make(data, proj, state(tmp_path))
    f = proj / "a.py"
    first = run(h.snapshot(f, b"one\n", "save"))
    assert first and local_index(proj).is_file()
    # the project's index becomes unusable (newer schema)
    con = sqlite3.connect(local_index(proj))
    con.execute("PRAGMA user_version=99")
    con.commit()
    con.close()
    h2 = make(data, proj, state(tmp_path))
    second = run(h2.snapshot(f, b"two\n", "save"))
    assert second is not None and not second.partition(":")[0].endswith(LOCAL_SUFFIX)
    assert run(h2.read(second)) == b"two\n"


def test_reading_merges_both_places(tmp_path: Path, proj: Path, data: Path):
    f = proj / "a.py"
    old = make(data, proj, None)  # before the move: everything in the data folder
    s1 = run(old.snapshot(f, b"v1\n", "save"))
    s2 = run(old.snapshot(f, b"v2\n", "save"))
    assert s1 and s2
    h = make(data, proj, state(tmp_path))
    s3 = run(h.snapshot(f, b"v3\n", "save"))
    assert s3 and s3.partition(":")[0].endswith(LOCAL_SUFFIX)
    t = run(h.timeline(f))
    assert [run(h.read(e.id)) for e in t] == [b"v3\n", b"v2\n", b"v1\n"]
    assert [e.time_ms for e in t] == sorted((e.time_ms for e in t), reverse=True)
    assert len({e.id for e in t}) == 3
    assert (run(h.latest(f))).id == s3  # type: ignore[union-attr]
    assert (run(h.latest(f, before=s3))).id == s2  # type: ignore[union-attr]
    assert (run(h.latest(f, before=s2))).id == s1  # type: ignore[union-attr]
    assert run(h.latest(f, before=s1)) is None
    # the data folder's versions of a file stay readable by id
    assert run(h.read(s1)) == b"v1\n"


def test_same_version_in_both_places_is_shown_once(tmp_path: Path, proj: Path, data: Path):
    f = proj / "a.py"
    old = make(data, proj, None)
    run(old.snapshot(f, b"v1\n", "save"))
    h = make(data, proj, state(tmp_path))
    (e,) = run(h.timeline(f))
    # copy the row into the project's store: same time + same content
    mine = h._local_store(str(proj), writing=True)  # pyright: ignore[reportPrivateUsage]
    assert mine is not None
    h._local.ensure(proj, "history", "blobs")  # type: ignore[union-attr]  # pyright: ignore
    assert mine.snapshot(f, b"v1\n", "save", HistoryLimits(), now_ms=e.time_ms)
    assert len(run(h.timeline(f))) == 1


def test_deleted_files_merge_both_places(tmp_path: Path, proj: Path, data: Path):
    old = make(data, proj, None)
    run(old.snapshot(proj / "gone_old.py", b"o\n", "save"))
    h = make(data, proj, state(tmp_path))
    run(h.snapshot(proj / "gone_new.py", b"n\n", "save"))
    run(h.snapshot(proj / "alive.py", b"a\n", "save"))
    (proj / "alive.py").write_text("a\n")
    gone = run(h.deleted_files(proj))
    assert {Path(d.path).name for d in gone} == {"gone_old.py", "gone_new.py"}
    assert run(h.read(gone[0].last.id)) in (b"o\n", b"n\n")


def test_link_or_junction_keeps_it_in_the_data_folder(tmp_path: Path, proj: Path, data: Path):
    def is_link(p: object) -> bool:
        return Path(str(p)).name == "history"

    st = state(tmp_path, is_redirected=is_link)
    h = make(data, proj, st)
    f = proj / "a.py"
    assert run(h.snapshot(f, b"one\n", "save"))
    assert not local_index(proj).exists()
    assert any(data.glob("*/index.db"))
    assert len(run(h.timeline(f))) == 1


@pytest.mark.parametrize("name", ["index.db-wal", "index.db-shm", "index.db-journal"])
def test_a_linked_journal_file_keeps_it_in_the_data_folder(
    tmp_path: Path, proj: Path, data: Path, name: str
):
    """Suspected review item: SQLite opens and writes index.db-wal / -shm / -journal next
    to the database; a link there (in a copied folder) would make it write elsewhere."""
    f = proj / "a.py"
    h = make(data, proj, state(tmp_path))
    assert run(h.snapshot(f, b"one\n", "save"))
    st = state(tmp_path, is_redirected=lambda p: Path(str(p)).name == name)
    assert st.history_dir(proj, writing=True) is None
    assert st.history_dir(proj, writing=False) is None
    h2 = make(data, proj, st)
    assert run(h2.timeline(f)) == []  # not opened, not even for reading
    sid = run(h2.snapshot(f, b"two\n", "save"))
    assert sid is not None and not sid.partition(":")[0].endswith(LOCAL_SUFFIX)


def test_link_hides_an_existing_project_store(tmp_path: Path, proj: Path, data: Path):
    f = proj / "a.py"
    h = make(data, proj, state(tmp_path))
    assert run(h.snapshot(f, b"one\n", "save"))
    redirected = make(data, proj, state(tmp_path, is_redirected=lambda p: True))
    assert run(redirected.timeline(f)) == []  # the folder is not followed, not even for reading


def test_retention_applies_per_store(tmp_path: Path, proj: Path, data: Path):
    f = proj / "a.py"
    lim = HistoryLimits(max_days=1)
    h = make(data, proj, state(tmp_path), lim)
    old = make(data, proj, None, lim)
    now = int(__import__("time").time() * 1000)
    s = h.store_for(f)
    h._local.ensure(proj, "history", "blobs")  # type: ignore[union-attr]  # pyright: ignore
    s.snapshot(f, b"a\n", "save", lim, now_ms=now - 5 * DAY)
    s.snapshot(f, b"b\n", "save", lim, now_ms=now - 4 * DAY)
    s.snapshot(f, b"c\n", "save", lim, now_ms=now)
    d = old.store_for(f)
    d.snapshot(f, b"x\n", "save", lim, now_ms=now - 6 * DAY)
    d.snapshot(f, b"y\n", "save", lim, now_ms=now - 1000)
    h2 = make(data, proj, state(tmp_path), lim)
    assert len(run(h2.timeline(f))) == 5
    r = run(h2.prune())
    assert r.rows == 3  # two in the project store, one in the data store
    assert [run(h2.read(e.id)) for e in run(h2.timeline(f))] == [b"c\n", b"y\n"]
    st = run(h2.stats())
    assert st.stores == 2 and st.snapshots == 2


def test_excluded_and_big_files_are_skipped_in_the_project_store(
    tmp_path: Path, proj: Path, data: Path
):
    h = make(data, proj, state(tmp_path), HistoryLimits(max_file_bytes=10))
    assert run(h.snapshot(proj / "big.py", b"x" * 100, "save")) is None
    assert run(h.snapshot(proj / "node_modules" / "m.js", b"x\n", "save")) is None
    assert not local_index(proj).exists()


# --- a foreign store ------------------------------------------------------------------------------


def _foreign(
    tmp_path: Path, proj: Path, data: Path
) -> tuple[LocalHistory, Path, sqlite3.Connection]:
    h = make(data, proj, state(tmp_path))
    f = proj / "a.py"
    assert run(h.snapshot(f, b"real\n", "save"))
    # the prune that follows a store's first snapshot runs on the writer thread: wait for it,
    # or it may take the forged (ancient) rows the caller is about to insert
    h._writer.submit(lambda: None).result(timeout=30)  # pyright: ignore[reportPrivateUsage]
    con = sqlite3.connect(local_index(proj), isolation_level=None)
    return h, f, con


def _insert(con: sqlite3.Connection, key: str, path: Any, blob: Any, **kw: Any) -> None:
    con.execute(
        "INSERT INTO snapshot (key, path, time_ms, reason, blob, size, stored, lines,"
        " checkpoint_id, meta) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (
            key,
            path,
            kw.get("time_ms", 1),
            kw.get("reason", "save"),
            blob,
            kw.get("size", 5),
            kw.get("stored", 5),
            None,
            None,
            kw.get("meta"),
        ),
    )


def test_hostile_rows_are_dropped(tmp_path: Path, proj: Path, data: Path):
    h, f, con = _foreign(tmp_path, proj, data)
    from untitled3000.core.history_policy import store_key

    key = store_key(f)
    good = "a" * 64
    outside = str(tmp_path / "outside" / "x.py")
    for bad_path in (
        outside,
        str(proj / ".." / "x.py"),
        "\\\\evil\\share\\x.py",
        "//evil/share/x.py",
        "C:\\Windows\\win.ini",
        str(proj / "con.txt") if os.name == "nt" else "../x",
        "rel/x.py",
        "",
        b"bytes",
        42,
    ):
        _insert(con, key, bad_path, good)
    _insert(con, key, str(f), "../../outside-blob")  # blob names a path
    _insert(con, key, str(f), "A" * 64)  # not lower-case hex
    _insert(con, key, str(f), good, time_ms="soon")  # text where a number belongs
    _insert(con, key, str(f), good, size="big")
    _insert(con, key, str(f), good, stored="many")
    _insert(con, key, str(f), good, reason=b"\x00\x01")
    con.close()
    f.write_bytes(b"real\n")  # on disk: only the rows' (bad) paths could count as deleted
    t = run(h.timeline(f))
    assert [run(h.read(e.id)) for e in t] == [b"real\n"]
    assert [e.path for e in run(h.deleted_files(proj))] == []  # nothing outside is checked
    h2 = make(data, proj, state(tmp_path))
    assert len(run(h2.timeline(f))) == 1


def test_rows_with_junk_times_are_dropped_and_hide_nothing(tmp_path: Path, proj: Path, data: Path):
    """Review A1-5: a time_ms far in the future, negative or text is no version, is pruned,
    and does not hide the file's real newest version (a junk row sorts first: it used to
    keep a really deleted file out of Restore Deleted File)."""
    h, f, con = _foreign(tmp_path, proj, data)
    from untitled3000.core.history_policy import store_key

    for t in (2**62, -5, "soon"):
        _insert(con, store_key(f), str(f), "d" * 64, time_ms=t)
    con.close()
    (e,) = run(h.timeline(f))
    assert run(h.read(e.id)) == b"real\n"
    latest = run(h.latest(f))
    assert latest is not None and latest.id == e.id
    assert [d.path for d in run(h.deleted_files(proj))] == [str(f)]  # a.py is not on disk
    run(h.prune())  # (the prune after opening may have run already: count what is left)
    con = sqlite3.connect(local_index(proj))
    assert con.execute("SELECT count(*) FROM snapshot").fetchone()[0] == 1
    con.close()


def test_hostile_rows_never_make_prune_touch_files_outside(tmp_path: Path, proj: Path, data: Path):
    h, f, con = _foreign(tmp_path, proj, data)
    from untitled3000.core.history_policy import store_key

    victim = tmp_path / "victim"
    victim.write_text("keep me")
    for blob in ("../../../../victim", str(victim), "..\\..\\victim"):
        _insert(con, store_key(f) + "x", str(f), blob, time_ms=1)
    con.close()
    # the junk rows go; the prune that follows the first snapshot may have taken them
    # already, so the result's count is not asserted
    run(h.prune())
    con = sqlite3.connect(local_index(proj), isolation_level=None)
    try:
        left = con.execute("SELECT blob FROM snapshot WHERE blob LIKE '%victim%'").fetchall()
    finally:
        con.close()
    assert left == []
    assert victim.read_text() == "keep me"


def test_hostile_blob_that_inflates_is_refused(tmp_path: Path, proj: Path, data: Path):
    h, f, con = _foreign(tmp_path, proj, data)
    import hashlib

    bomb_src = b"\0" * (8 * 1024 * 1024)
    digest = hashlib.sha256(bomb_src).hexdigest()
    store = h.store_for(f)
    p = store.blob_path(digest)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(zlib.compress(bomb_src))
    from untitled3000.core.history_policy import store_key

    _insert(con, store_key(f), str(f), digest, time_ms=5, size=10, stored=p.stat().st_size)
    con.close()
    e = next(x for x in run(h.timeline(f)) if x.blob == digest)
    assert run(h.read(e.id)) is None


def test_a_foreign_version_bigger_than_the_file_limit_is_not_offered(
    tmp_path: Path, proj: Path, data: Path
):
    """Review A1-3: a forged row with a huge size and a blob that compresses to almost
    nothing must not be listed, nor read (Compare / Restore would inflate and diff it)."""
    h, f, con = _foreign(tmp_path, proj, data)
    import hashlib

    from untitled3000.core.history_policy import foreign_read_limit, store_key

    big = b"x" * (foreign_read_limit(HistoryLimits().max_file_bytes) + 1)
    digest = hashlib.sha256(big).hexdigest()
    p = h.store_for(f).blob_path(digest)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(zlib.compress(big))
    _insert(con, store_key(f), str(f), digest, time_ms=5, size=len(big), stored=p.stat().st_size)
    rid = con.execute("SELECT max(id) FROM snapshot").fetchone()[0]
    con.close()
    listed = {e.blob for e in run(h.timeline(f))}
    assert listed and digest not in listed
    sid = f"{h.store_for(f).id}:{rid}"
    assert run(h.entry(sid)) is None and run(h.read(sid)) is None
    # a user who raised history.max_file_kb sees such versions (it could have written them)
    h2 = make(data, proj, state(tmp_path), HistoryLimits(max_file_bytes=len(big)))
    assert digest in {e.blob for e in run(h2.timeline(f))}
    assert run(h2.read(sid)) == big


def test_hostile_encoding_info_is_reduced(tmp_path: Path, proj: Path, data: Path):
    h, f, con = _foreign(tmp_path, proj, data)
    from untitled3000.core.history_policy import store_key

    _insert(
        con,
        store_key(f),
        str(f),
        "b" * 64,
        time_ms=9,
        meta='{"encoding": "rot13", "bom": 5, "eol": "x", "evil": [1]}',
    )
    _insert(
        con, store_key(f), str(f), "c" * 64, time_ms=8, meta='{"encoding": "latin-1", "bom": true}'
    )
    con.close()
    infos = {e.blob[0]: e.encoding_info for e in run(h.timeline(f))}
    assert infos["b"] is None
    assert infos["c"] == {"encoding": "latin-1", "bom": True}


def test_garbage_index_does_not_raise(tmp_path: Path, proj: Path, data: Path):
    h = make(data, proj, state(tmp_path))
    f = proj / "a.py"
    d = local_index(proj).parent
    d.mkdir(parents=True)
    local_index(proj).write_bytes(b"this is not sqlite" * 1000)
    assert run(h.timeline(f)) == []
    assert run(h.read("0123456789abcdef-p:1")) is None
    sid = run(h.snapshot(f, b"fresh\n", "save"))  # the project's file is left alone
    assert sid is not None and not sid.partition(":")[0].endswith(LOCAL_SUFFIX)


GARBAGE = b"this is not sqlite" * 1000


def corrupt_project(proj: Path) -> Path:
    idx = local_index(proj)
    idx.parent.mkdir(parents=True)
    idx.write_bytes(GARBAGE)
    (idx.parent / "index.db-wal").write_bytes(b"wal bytes")
    (idx.parent / "index.db-shm").write_bytes(b"shm bytes")
    return idx


def tree_bytes(d: Path) -> dict[str, bytes]:
    return {str(p.relative_to(d)): p.read_bytes() for p in sorted(d.rglob("*")) if p.is_file()}


def asking(data: Path, proj: Path, tmp_path: Path) -> tuple[LocalHistory, list[tuple[str, Path]]]:
    asked: list[tuple[str, Path]] = []
    h = LocalHistory(
        data,
        roots=lambda: [proj],
        local_state=state(tmp_path),
        on_corrupt=lambda root, index: asked.append((root, index)),
    )
    return h, asked


def test_corrupt_project_store_is_untouched_until_the_user_decides(
    tmp_path: Path, proj: Path, data: Path
):
    idx = corrupt_project(proj)
    before = tree_bytes(idx.parent)
    h, asked = asking(data, proj, tmp_path)
    f = proj / "a.py"
    sid = run(h.snapshot(f, b"one\n", "save"))
    assert sid is not None and not sid.partition(":")[0].endswith(LOCAL_SUFFIX)  # data folder
    assert run(h.snapshot(f, b"two\n", "save"))
    assert [e.reason for e in run(h.timeline(f))] == ["save", "save"]  # nothing is lost
    assert len(asked) == 1 and asked[0][1] == idx
    assert tree_bytes(idx.parent) == before  # not renamed, not deleted, not created into
    assert not list(idx.parent.glob("index.db.corrupt-*"))


def test_replace_moves_the_damaged_file_aside_and_the_store_works(
    tmp_path: Path, proj: Path, data: Path
):
    idx = corrupt_project(proj)
    h, asked = asking(data, proj, tmp_path)
    f = proj / "a.py"
    assert run(h.snapshot(f, b"one\n", "save"))  # data folder
    h.corrupt_asked(asked[0][0])

    async def go() -> Any:
        assert await h.resolve_corrupt(asked[0][0], replace=True)
        return await h.snapshot(f, b"two\n", "save")

    sid = run(go())
    assert sid is not None and sid.partition(":")[0].endswith(LOCAL_SUFFIX)
    (aside,) = idx.parent.glob("index.db.corrupt-*")
    assert aside.read_bytes() == GARBAGE
    assert [e.reason for e in run(h.timeline(f))] == ["save", "save"]  # both places merged
    assert len(asked) == 1


def test_keep_leaves_every_byte_and_uses_the_data_folder(tmp_path: Path, proj: Path, data: Path):
    idx = corrupt_project(proj)
    before = tree_bytes(idx.parent)
    h, asked = asking(data, proj, tmp_path)
    f = proj / "a.py"

    async def go() -> Any:
        first = await h.snapshot(f, b"one\n", "save")
        assert await h.resolve_corrupt(asked[0][0], replace=False)
        second = await h.snapshot(f, b"two\n", "save")
        return first, second, await h.timeline(f)

    first, second, timeline = run(go())
    assert first and second and len(timeline) == 2
    assert not second.partition(":")[0].endswith(LOCAL_SUFFIX)
    assert tree_bytes(idx.parent) == before
    assert len(asked) == 1


def test_the_question_is_asked_once_per_project_and_session(tmp_path: Path, proj: Path, data: Path):
    corrupt_project(proj)
    h, asked = asking(data, proj, tmp_path)
    f = proj / "a.py"
    for i in range(5):
        run(h.snapshot(f, f"v{i}\n".encode(), "save"))
        run(h.timeline(f))
    run(h.resolve_corrupt(str(proj), replace=False))
    run(h.snapshot(f, b"later\n", "save"))
    assert len(asked) == 1
    # a new session (a new service) asks again: nothing is remembered
    h2, asked2 = asking(data, proj, tmp_path)
    run(h2.timeline(f))
    assert len(asked2) == 1


def test_a_save_while_the_question_is_open_does_not_wait(tmp_path: Path, proj: Path, data: Path):
    corrupt_project(proj)
    h, asked = asking(data, proj, tmp_path)  # nobody answers: the question stays open
    f = proj / "a.py"

    async def go() -> list[float]:
        times = []
        for i in range(3):
            t = time.monotonic()
            assert await h.snapshot(f, f"v{i}\n".encode(), "save")
            times.append(time.monotonic() - t)
        return times

    assert max(run(go())) < 3  # no waiting for an answer
    assert len(asked) == 1


def test_failed_replace_keeps_the_data_folder(
    tmp_path: Path, proj: Path, data: Path, monkeypatch: pytest.MonkeyPatch
):
    idx = corrupt_project(proj)
    h, asked = asking(data, proj, tmp_path)
    f = proj / "a.py"
    run(h.snapshot(f, b"one\n", "save"))

    real = os.replace

    def no_move(src: Any, dst: Any) -> None:
        if Path(src).name == "index.db":
            raise OSError("locked")
        real(src, dst)

    monkeypatch.setattr(store_mod.os, "replace", no_move)

    async def go() -> Any:
        ok = await h.resolve_corrupt(asked[0][0], replace=True)
        return ok, await h.snapshot(f, b"two\n", "save")

    ok, sid = run(go())
    assert not ok and sid and not sid.partition(":")[0].endswith(LOCAL_SUFFIX)
    assert idx.read_bytes() == GARBAGE


def test_oversized_index_is_not_opened(
    tmp_path: Path, proj: Path, data: Path, monkeypatch: pytest.MonkeyPatch
):
    h = make(data, proj, state(tmp_path))
    f = proj / "a.py"
    assert run(h.snapshot(f, b"one\n", "save"))
    monkeypatch.setattr(store_mod, "MAX_INDEX_BYTES", 10)
    h2 = make(data, proj, state(tmp_path))
    assert run(h2.timeline(f)) == []
    sid = run(h2.snapshot(f, b"two\n", "save"))  # unusable in the project: data folder
    assert sid is not None and not sid.partition(":")[0].endswith(LOCAL_SUFFIX)


def test_snapshot_ids_of_unknown_projects_are_refused(tmp_path: Path, proj: Path, data: Path):
    h = make(data, proj, state(tmp_path))
    for sid in ("../x:1", "ffffffffffffffff-p:1", "..:1", "x/y:1", ":1", "nocolon"):
        assert run(h.read(sid)) is None
        assert run(h.entry(sid)) is None


@pytest.mark.skipif(os.name != "nt", reason="WSL paths are Windows paths")
def test_versions_of_a_wsl_project_are_readable(tmp_path: Path) -> None:
    r"""Review A1-2: the store of a project inside WSL is untrusted like every project store;
    its rows (canonical ``\\wsl.localhost\`` paths) must be listed and readable."""
    root = r"\\wsl.localhost\Ubuntu\home\me\p"
    s = store_mod.ProjectStore(tmp_path / "h", root, store_id="w-p", untrusted=True)
    f = root + r"\src\a.py"
    sid = s.snapshot(f, b"one\n", "save", HistoryLimits())
    assert sid is not None
    (e,) = s.timeline(f)
    assert e.id == sid and e.path == f
    latest = s.latest(f)
    assert latest is not None and latest.id == sid
    rid = s.row_id(sid)
    assert rid is not None and s.read(rid) == b"one\n"
    assert [x.path for x in s.files()] == [f]


UNC_ROOT = r"\\wsl.localhost\Ubuntu-22.04\home\me\crates"


@pytest.mark.skipif(os.name != "nt", reason="WSL paths are Windows paths")
def test_network_root_never_gets_a_project_store(
    tmp_path: Path, data: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    r"""A UNC / WSL root keeps its history in the data folder: no store is built in the
    project, whatever the drive type says; versions written there by 0.8.0's fallback are
    listed as before."""
    from untitled3000.services.local_history import service as service_mod

    f = UNC_ROOT + r"\src\a.py"
    old = LocalHistory(data, roots=lambda: [UNC_ROOT])  # 0.8.0 fallback: data folder
    s1 = run(old.snapshot(f, b"v1\n", "save"))
    assert s1 and not s1.partition(":")[0].endswith(LOCAL_SUFFIX)

    built: list[Path] = []
    real = service_mod.ProjectStore

    def spy(directory: Path, *a: Any, **kw: Any) -> Any:
        built.append(directory)
        return real(directory, *a, **kw)

    monkeypatch.setattr(service_mod, "ProjectStore", spy)
    h = LocalHistory(data, roots=lambda: [UNC_ROOT], local_state=state(tmp_path))
    s2 = run(h.snapshot(f, b"v2\n", "save"))
    assert s2 and not s2.partition(":")[0].endswith(LOCAL_SUFFIX)
    t = run(h.timeline(f))
    assert [run(h.read(e.id)) for e in t] == [b"v2\n", b"v1\n"]
    assert run(h.latest(f)) is not None
    assert built and all(d.is_relative_to(data) for d in built)


def test_history_dir_is_none_for_network_roots(tmp_path: Path) -> None:
    st = state(tmp_path)
    for root in (r"\\srv\share\p", r"\\wsl$\Ubuntu\home\p", "//srv/share/p"):
        assert st.history_dir(Path(root), writing=True) is None
        assert st.history_dir(Path(root), writing=False) is None


def test_failed_read_is_not_repeated(
    tmp_path: Path, proj: Path, data: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    f = proj / "a.py"
    first = run(make(data, proj, state(tmp_path)).snapshot(f, b"one\n", "save"))
    assert first and local_index(proj).is_file()
    h = make(data, proj, state(tmp_path))
    opened: list[str] = []
    real_open = store_mod.ProjectStore._open

    def locked(self: store_mod.ProjectStore) -> Any:
        if self.untrusted:
            opened.append(self.id)
            raise sqlite3.OperationalError("database is locked")
        return real_open(self)

    monkeypatch.setattr(store_mod.ProjectStore, "_open", locked)
    assert run(h.timeline(f)) == []
    n = len(opened)
    assert n >= 1
    start = time.monotonic()
    for _ in range(3):
        assert run(h.timeline(f)) == []
        assert run(h.latest(f)) is None
    assert len(opened) == n and time.monotonic() - start < 2
    # writes go to the data folder from now on, without touching the project store either
    sid = run(h.snapshot(f, b"two\n", "save"))
    assert sid and not sid.partition(":")[0].endswith(LOCAL_SUFFIX)
    assert len(opened) == n
    assert [run(h.read(e.id)) for e in run(h.timeline(f))] == [b"two\n"]
