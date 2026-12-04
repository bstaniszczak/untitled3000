"""A hostile ``index.db`` in a project's history folder (review A1-1): it must never hang or
exhaust the editor. Every call under test runs in a daemon thread joined with a timeout, so
a regression fails here instead of hanging the suite."""

from __future__ import annotations

import asyncio
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from untitled3000.core import project_state as ps
from untitled3000.core.async_bridge import AsyncRuntime
from untitled3000.core.history_policy import HistoryLimits
from untitled3000.core.textfile import TextFormat
from untitled3000.services.local_history import LocalHistory
from untitled3000.services.local_history import store as store_mod
from untitled3000.services.local_history.recorder import HistoryRecorder
from untitled3000.services.local_history.service import LOCAL_SUFFIX
from untitled3000.services.local_history.store import ProjectStore, StoreUnavailable

#: generous: the fixed code answers in milliseconds; a hang never ends
JOIN_S = 20.0

_COLUMNS = (
    "i AS id, 'k' || (i % 2) AS key, 'p' AS path, i AS time_ms, 'save' AS reason,"
    " printf('%064x', i) AS blob, 1 AS size, 1 AS stored, NULL AS lines,"
    " NULL AS checkpoint_id, NULL AS meta"
)
ENDLESS = f"""
CREATE TABLE info (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE VIEW snapshot AS WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n)
    SELECT {_COLUMNS} FROM n;
PRAGMA user_version = 1;
"""
HUGE_ROWS = 3_000_000
HUGE = f"""
CREATE TABLE info (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE VIEW snapshot AS WITH RECURSIVE n(i) AS
    (SELECT 1 UNION ALL SELECT i + 1 FROM n LIMIT {HUGE_ROWS})
    SELECT {_COLUMNS} FROM n;
CREATE TRIGGER swallow INSTEAD OF INSERT ON snapshot BEGIN SELECT 1; END;
PRAGMA user_version = 1;
"""


def call[T](fn: Callable[[], T], timeout: float = JOIN_S) -> T:
    """``fn()`` in a daemon thread; fails (never hangs) when it does not return in time."""
    box: dict[str, Any] = {}

    def run() -> None:
        try:
            box["value"] = fn()
        except BaseException as e:
            box["error"] = e

    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(timeout)
    assert not t.is_alive(), f"{fn} did not return within {timeout} s (hang)"
    if "error" in box:
        raise box["error"]
    return box["value"]


def make_db(path: Path, script: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    try:
        conn.executescript(script)
    finally:
        conn.close()
    return path


def hardened(path: Path, budget_s: float) -> sqlite3.Connection:
    """A connection opened like the store opened it before the fix (trusted_schema=OFF,
    defensive), plus a deadline so the proof itself cannot hang."""
    conn = sqlite3.connect(path, isolation_level=None)
    conn.execute("PRAGMA trusted_schema=OFF")
    conn.setconfig(sqlite3.SQLITE_DBCONFIG_DEFENSIVE, True)
    end = time.monotonic() + budget_s
    conn.set_progress_handler(lambda: 1 if time.monotonic() > end else 0, 1000)
    return conn


@pytest.fixture
def proj(tmp_path: Path) -> Path:
    p = tmp_path / "proj"
    p.mkdir()
    return p


def history_db(proj: Path) -> Path:
    return proj / ".untitled" / "local" / "history" / "index.db"


# -- the reproduction: what the old code ran, under the old pragmas ---------------------------


def test_sqlite_runs_an_endless_view_under_the_old_pragmas(tmp_path: Path) -> None:
    db = make_db(tmp_path / "index.db", ENDLESS)
    conn = hardened(db, budget_s=0.5)
    try:
        # the old save path: prior_disk -> latest_sync -> this query never returns
        with pytest.raises(sqlite3.OperationalError, match="interrupt"):
            conn.execute(
                "SELECT blob FROM snapshot WHERE key=? ORDER BY time_ms DESC, id DESC LIMIT 1",
                ("no such key",),
            ).fetchone()
    finally:
        conn.close()


def test_sqlite_accepts_a_huge_view_with_an_instead_of_trigger(tmp_path: Path) -> None:
    db = make_db(tmp_path / "index.db", HUGE)
    conn = hardened(db, budget_s=10.0)
    try:
        # the snapshot's INSERT "succeeds" (the trigger swallows it) ...
        conn.execute(
            "INSERT INTO snapshot (key, path, time_ms, reason, blob, size, stored)"
            " VALUES ('k', 'p', 1, 'save', ?, 1, 1)",
            ("a" * 64,),
        )
        # ... and the old prune's SELECT (no LIMIT) yields millions of valid-looking rows
        cur = conn.execute("SELECT id, key, time_ms, blob, stored FROM snapshot")
        n = 0
        for _ in cur:
            n += 1
            if n > store_mod.PRUNE_MAX_ROWS:
                break
        assert n > store_mod.PRUNE_MAX_ROWS
    finally:
        conn.close()


# -- the fix -----------------------------------------------------------------------------------


@pytest.mark.parametrize("script", [ENDLESS, HUGE], ids=["endless-view", "huge-view-trigger"])
def test_an_untrusted_store_with_a_foreign_schema_is_refused(tmp_path: Path, script: str) -> None:
    db = make_db(tmp_path / "h" / "index.db", script)
    before = db.read_bytes()
    s = ProjectStore(db.parent, str(tmp_path), store_id="x-p", untrusted=True)
    sid = call(lambda: s.snapshot(tmp_path / "a.py", b"x\n", "save", HistoryLimits()))
    assert sid is None
    assert isinstance(s.write_error, StoreUnavailable)
    assert call(lambda: s.timeline(tmp_path / "a.py")) == []
    assert call(lambda: s.latest(tmp_path / "a.py")) is None
    assert call(lambda: s.prune(HistoryLimits())) == store_mod.PruneResult()
    # the foreign file is never changed, moved or "repaired"
    assert db.read_bytes() == before
    assert sorted(p.name for p in db.parent.iterdir()) == ["index.db"]


@pytest.mark.parametrize(
    "extra",
    [
        "CREATE TABLE extra (x);",
        "CREATE VIEW v AS SELECT 1;",
        "CREATE INDEX snapshot_heavy ON snapshot (length(path));",
        "CREATE TRIGGER t AFTER INSERT ON snapshot BEGIN SELECT 1; END;",
        "ALTER TABLE snapshot ADD COLUMN extra TEXT;",
    ],
    ids=["table", "view", "expression-index", "trigger", "column"],
)
def test_any_unexpected_schema_object_refuses_the_store(tmp_path: Path, extra: str) -> None:
    d = tmp_path / "h"
    good = ProjectStore(d, str(tmp_path), untrusted=True)
    assert good.snapshot(tmp_path / "a.py", b"x\n", "save", HistoryLimits()) is not None
    conn = sqlite3.connect(d / "index.db")
    conn.executescript(extra)
    conn.close()
    s = ProjectStore(d, str(tmp_path), untrusted=True)
    assert call(lambda: s.timeline(tmp_path / "a.py")) == []
    assert s.snapshot(tmp_path / "a.py", b"y\n", "save", HistoryLimits()) is None
    assert isinstance(s.write_error, StoreUnavailable)
    # the user's own store in the data folder is not checked like that
    trusted = ProjectStore(d, str(tmp_path))
    assert len(trusted.timeline(tmp_path / "a.py")) == 1


def test_a_store_this_editor_made_passes_the_check(tmp_path: Path) -> None:
    d = tmp_path / "h"
    a = ProjectStore(d, str(tmp_path), untrusted=True)
    assert a.snapshot(tmp_path / "a.py", b"x\n", "save", HistoryLimits()) is not None
    b = ProjectStore(d, str(tmp_path), untrusted=True)  # a fresh process opening it again
    assert [e.reason for e in b.timeline(tmp_path / "a.py")] == ["save"]
    assert b.snapshot(tmp_path / "a.py", b"y\n", "save", HistoryLimits()) is not None


def test_every_statement_has_a_deadline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Defence in depth: even when a hostile schema got past the check, a statement is
    interrupted after STATEMENT_BUDGET_S and the store is not used again."""
    monkeypatch.setattr(ProjectStore, "_check_schema", lambda self, conn: None)
    monkeypatch.setattr(store_mod, "STATEMENT_BUDGET_S", 0.3)
    monkeypatch.setattr(store_mod, "BUSY_TIMEOUT_MS", 200)
    db = make_db(tmp_path / "h" / "index.db", ENDLESS)
    s = ProjectStore(db.parent, str(tmp_path), store_id="x-p", untrusted=True)
    assert call(lambda: s.latest(tmp_path / "a.py")) is None
    assert call(lambda: s.snapshot(tmp_path / "a.py", b"x\n", "save", HistoryLimits())) is None
    assert s.write_error is not None
    assert call(lambda: s.timeline(tmp_path / "a.py")) == []  # unavailable: no query at all


@pytest.mark.parametrize("script", [ENDLESS, HUGE], ids=["endless-view", "huge-view-trigger"])
def test_the_service_falls_back_to_the_data_folder(tmp_path: Path, proj: Path, script: str) -> None:
    make_db(history_db(proj), script)
    before = history_db(proj).read_bytes()
    st = ps.LocalState(tmp_path / "data", path_class=lambda _p: "local")
    h = LocalHistory(tmp_path / "data" / "history", roots=lambda: [proj], local_state=st)
    f = proj / "a.py"
    sid = call(lambda: asyncio.run(h.snapshot(f, b"one\n", "save")))
    assert sid is not None and not sid.partition(":")[0].endswith(LOCAL_SUFFIX)
    assert [e.id for e in call(lambda: h.timeline_sync(f))] == [sid]
    assert history_db(proj).read_bytes() == before
    h.shutdown()


# -- the invariant: a save, a discard and a reload never wait on the store ----------------------


@pytest.fixture
def stuck(monkeypatch: pytest.MonkeyPatch) -> Iterator[threading.Event]:
    """Every store call (they all go through ``_run``) blocks until the event is set — a
    store hung on a lock, a slow query, a network disk."""
    release = threading.Event()
    original = ProjectStore._run  # pyright: ignore[reportPrivateUsage]

    def blocked(self: ProjectStore, fn: Any, default: Any, what: str) -> Any:
        release.wait(60)
        return original(self, fn, default, what)

    monkeypatch.setattr(ProjectStore, "_run", blocked)
    yield release
    release.set()


@pytest.fixture
def runtime() -> Iterator[AsyncRuntime]:
    rt = AsyncRuntime().start()
    yield rt
    rt.shutdown()


def recorder(tmp_path: Path, runtime: AsyncRuntime) -> HistoryRecorder:
    proj = tmp_path / "proj"
    proj.mkdir(exist_ok=True)
    h = LocalHistory(tmp_path / "data", roots=lambda: [proj], limits=HistoryLimits)
    return HistoryRecorder(h, runtime.submit)


def contents(rec: HistoryRecorder, path: Path) -> list[bytes]:
    s = rec.history.store_for(path)
    out: list[bytes] = []
    for e in s.timeline(path):
        rid = s.row_id(e.id)
        out.append((s.read(rid) if rid is not None else None) or b"")
    return out


def wait_for(cond: Callable[[], bool], timeout: float = 10.0) -> None:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return
        time.sleep(0.02)
    raise AssertionError("timed out")


def test_a_save_never_waits_on_the_store(
    tmp_path: Path, runtime: AsyncRuntime, stuck: threading.Event
) -> None:
    from untitled3000.ui.documents import _write_recorded  # pyright: ignore[reportPrivateUsage]

    rec = recorder(tmp_path, runtime)
    f = tmp_path / "proj" / "a.py"
    f.write_bytes(b"before\n")
    call(lambda: _write_recorded(f, b"after\n", TextFormat(), atomic=True, history=rec), 5.0)
    assert f.read_bytes() == b"after\n"  # written while the store is stuck
    stuck.set()
    # the history catches up afterwards: the replaced content, then the saved one
    wait_for(lambda: contents(rec, f) == [b"after\n", b"before\n"])


def test_a_discard_waits_only_for_reading_the_file(
    tmp_path: Path, runtime: AsyncRuntime, stuck: threading.Event
) -> None:
    rec = recorder(tmp_path, runtime)
    f = tmp_path / "proj" / "a.py"
    f.write_bytes(b"work\n")
    call(lambda: runtime.submit(rec.snapshot_before_revert(f)).result(5.0), 5.0)
    f.write_bytes(b"discarded by git\n")  # what the discard does right after
    stuck.set()
    wait_for(lambda: contents(rec, f) == [b"work\n"])


def test_a_reload_never_waits_on_the_store(
    tmp_path: Path, runtime: AsyncRuntime, stuck: threading.Event
) -> None:
    rec = recorder(tmp_path, runtime)
    f = tmp_path / "proj" / "a.py"
    f.write_bytes(b"from outside\n")
    call(lambda: rec.record_reload(f, "buffer\n", TextFormat()), 5.0)
    stuck.set()
    wait_for(lambda: contents(rec, f) == [b"from outside\n", b"buffer\n"])


def test_a_save_into_a_hostile_project_store_is_not_held(
    tmp_path: Path, runtime: AsyncRuntime, proj: Path
) -> None:
    from untitled3000.ui.documents import _write_recorded  # pyright: ignore[reportPrivateUsage]

    make_db(history_db(proj), ENDLESS)
    st = ps.LocalState(tmp_path / "data", path_class=lambda _p: "local")
    h = LocalHistory(tmp_path / "data" / "history", roots=lambda: [proj], local_state=st)
    rec = HistoryRecorder(h, runtime.submit)
    f = proj / "a.py"
    f.write_bytes(b"old\n")
    call(lambda: _write_recorded(f, b"new\n", TextFormat(), atomic=True, history=rec), 5.0)
    assert f.read_bytes() == b"new\n"
    # the versions land in the data folder
    wait_for(lambda: [e.reason for e in h.timeline_sync(f)] == ["save", "save"])
    h.shutdown()
