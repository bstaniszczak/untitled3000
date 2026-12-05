from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable
from pathlib import Path
from typing import Any

import pytest

from untitled3000.core.history_policy import HistoryLimits
from untitled3000.core.settings import Settings
from untitled3000.services.local_history import LocalHistory, history_dir


def run[T](coro: Awaitable[T]) -> T:
    async def main() -> T:
        return await coro

    return asyncio.run(main())


@pytest.fixture
def proj(tmp_path: Path) -> Path:
    p = tmp_path / "proj"
    p.mkdir()
    return p


def make(tmp_path: Path, proj: Path, **kw: Any) -> LocalHistory:
    return LocalHistory(tmp_path / "history", roots=lambda: [proj], **kw)


def test_limits_are_read_at_every_call(tmp_path: Path, proj: Path) -> None:
    current = [HistoryLimits()]
    h = make(tmp_path, proj, limits=lambda: current[0])
    assert h.limits().enabled
    current[0] = HistoryLimits(enabled=False)
    assert not h.limits().enabled


def test_history_dir_follows_u3k_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("U3K_HOME", str(tmp_path / "home"))
    assert history_dir() == tmp_path / "home" / "data" / "history"


def test_api_flow(tmp_path: Path, proj: Path) -> None:
    h = make(tmp_path, proj)
    f = proj / "a.py"

    async def go() -> None:
        s1 = await h.snapshot(
            f, b"one\n", "save", encoding_info={"encoding": "utf-8", "bom": False}
        )
        s2 = await h.snapshot(f, b"two\n", "reload", checkpoint_id="cp-7")
        assert s1 and s2
        assert await h.snapshot(f, b"two\n", "save") is None  # identical
        t = await h.timeline(f)
        assert [e.reason for e in t] == ["reload", "save"]
        assert t[1].encoding_info == {"encoding": "utf-8", "bom": False}
        assert await h.read(s1) == b"one\n" and await h.read(s2) == b"two\n"
        assert (await h.latest(f)) == t[0]
        assert (await h.latest(f, before=s2)) == t[1]
        assert [e.id for e in await h.entries_for_checkpoint("cp-7")] == [s2]
        assert [e.id for e in await h.entries_for_checkpoint("cp-7", project_root=proj)] == [s2]
        assert await h.entries_for_checkpoint("nope") == []
        e = await h.entry(s1)
        assert e is not None and e.id == s1
        st = await h.stats()
        assert (st.snapshots, st.files, st.stores) == (2, 1, 1)
        assert await h.read("nostore:1") is None and await h.read("garbage") is None

    run(go())
    h.shutdown()


def test_layout_on_disk_and_noproject(tmp_path: Path, proj: Path) -> None:
    h = make(tmp_path, proj)
    outside = tmp_path / "elsewhere" / "n.txt"

    async def go() -> None:
        assert await h.snapshot(proj / "a.py", b"x", "save")
        assert await h.snapshot(outside, b"y", "save")
        assert [e.path for e in await h.timeline(outside)] == [str(outside)]
        assert await h.timeline(proj / "n.txt") == []

    run(go())
    names = sorted(p.name for p in (tmp_path / "history").iterdir())
    assert "_noproject" in names and len(names) == 2
    other = next(n for n in names if n != "_noproject")
    assert len(other) == 16
    assert (tmp_path / "history" / other / "index.db").is_file()
    assert (tmp_path / "history" / other / "blobs").is_dir()
    h.shutdown()


def test_nested_project_uses_the_deepest_root(tmp_path: Path, proj: Path) -> None:
    inner = proj / "inner"
    inner.mkdir()
    h = LocalHistory(tmp_path / "history", roots=lambda: [proj, inner])
    assert h.store_for(inner / "x.py").id != h.store_for(proj / "x.py").id
    assert h.store_for(inner / "x.py").id == h.store_for(inner / "y" / "z.py").id
    h.shutdown()


def test_settings_drive_limits(tmp_path: Path, proj: Path) -> None:
    settings = Settings()
    settings.set_layer("user", _layer({"history": {"max_file_kb": 1, "exclude": ["*.log"]}}))
    h = LocalHistory.from_settings(settings, roots=lambda: [proj], base_dir=tmp_path / "history")

    async def go() -> None:
        assert await h.snapshot(proj / "a.py", b"x" * 1024, "save")
        assert await h.snapshot(proj / "b.py", b"x" * 1025, "save") is None  # > 1 kB
        assert await h.snapshot(proj / "c.log", b"x", "save") is None
        assert await h.snapshot(proj / ".git" / "c", b"x", "save")  # exclude list replaced
        settings.set_layer("user", _layer({"history": {"enabled": False}}))
        assert await h.snapshot(proj / "d.py", b"x", "save") is None
        assert await h.timeline(proj / "a.py")  # reading still works

    run(go())
    h.shutdown()


def _layer(general: dict[str, Any]) -> Any:
    from untitled3000.core.settings import LayerData

    return LayerData(general=general)


def test_default_settings_declare_history_keys() -> None:
    from untitled3000.core import jsonc
    from untitled3000.core.paths import package_data_dir
    from untitled3000.core.settings import parse_settings_object

    s = Settings()
    data = parse_settings_object(jsonc.load(package_data_dir() / "default_settings.jsonc"))
    s.set_layer("default", data)
    lim = HistoryLimits.from_settings(s.get)
    assert lim == HistoryLimits()  # the shipped defaults equal the dataclass defaults


def test_deleted_files_async(tmp_path: Path, proj: Path) -> None:
    h = make(tmp_path, proj)
    (proj / "live.py").write_text("x")

    async def go() -> None:
        await h.snapshot(proj / "live.py", b"x", "save")
        await h.snapshot(proj / "dead.py", b"y", "save")
        out = await h.deleted_files(proj)
        assert [Path(d.path).name for d in out] == ["dead.py"]
        assert await h.deleted_files(None) == []

    run(go())
    h.shutdown()


def test_background_prune_at_open_and_every_n(tmp_path: Path, proj: Path) -> None:
    h = make(tmp_path, proj, prune_every=3)
    old = int((time.time() - 90 * 86400) * 1000)
    store = h.store_for(proj / "a.py")
    # old history written by an earlier run
    store.snapshot(proj / "a.py", b"v0", "save", HistoryLimits(), now_ms=old)
    store.snapshot(proj / "a.py", b"v1", "save", HistoryLimits(), now_ms=old + 1)
    store.snapshot(proj / "a.py", b"v2", "save", HistoryLimits(), now_ms=old + 2)
    h2 = make(tmp_path, proj, prune_every=3)  # a new process: the store is "opened" again

    async def go() -> None:
        assert await h2.snapshot(proj / "a.py", b"v3", "save")
        for _ in range(100):  # the prune runs on the writer thread, after the snapshot
            if len(await h2.timeline(proj / "a.py")) == 1:
                break
            await asyncio.sleep(0.05)
        assert [e.size for e in await h2.timeline(proj / "a.py")] == [2]

    run(go())
    h.shutdown()
    h2.shutdown()


def test_explicit_prune_and_never_raises(tmp_path: Path, proj: Path) -> None:
    h = make(tmp_path, proj, limits=lambda: HistoryLimits(max_total_bytes=0, max_days=0))

    async def go() -> None:
        await h.snapshot(proj / "a.py", b"1", "save")
        await h.snapshot(proj / "a.py", b"2", "save")
        r = await h.prune()
        assert r.rows == 1
        assert len(await h.timeline(proj / "a.py")) == 1

    run(go())
    h.shutdown()


def test_broken_roots_provider_and_unwritable_base_do_not_raise(tmp_path: Path) -> None:
    blocker = tmp_path / "blocker"
    blocker.write_text("a file where the history folder should be")

    def bad_roots() -> list[Path]:
        raise RuntimeError("boom")

    h = LocalHistory(blocker / "history", roots=bad_roots)

    async def go() -> None:
        assert await h.snapshot(tmp_path / "a.py", b"x", "save") is None
        assert await h.timeline(tmp_path / "a.py") == []
        assert (await h.stats()).snapshots == 0
        assert await h.deleted_files(None) == []

    run(go())
    h.shutdown()


def test_a_store_first_opened_by_id_keeps_its_id(tmp_path: Path, proj: Path) -> None:
    """After a restart a store may be opened first for reading one version by id (or for a
    prune of every store): the versions kept afterwards must carry the store's id, or they
    cannot be read back."""
    f = proj / "a.py"
    h = make(tmp_path, proj)
    s1 = run(h.snapshot(f, b"one\n", "save"))
    assert s1
    h.shutdown()

    for first in ("read", "prune"):
        h = make(tmp_path, proj)

        async def go(h: LocalHistory = h, first: str = first) -> None:
            if first == "read":
                assert await h.read(s1) == b"one\n"
            else:
                await h.prune()
            body = f"{first}\n".encode()
            s2 = await h.snapshot(f, body, "agent", checkpoint_id="cp-1")
            assert s2 and s2.split(":")[0] == s1.split(":")[0]
            assert await h.read(s2) == body
            assert (await h.timeline(f))[0].id == s2

        run(go())
        h.shutdown()
