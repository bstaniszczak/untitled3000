"""The scheduled background fetch skips repositories of folders that are not trusted
(``ui/git/hub.py``): no window, a ``ManualDispatcher`` and a stand-in application."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

from untitled3000.core.async_bridge import ManualDispatcher
from untitled3000.core.trust import TrustStore
from untitled3000.ui.git.hub import RepoHub, RepoState


def _hub(tmp_path: Path, minutes: int) -> tuple[RepoHub, TrustStore, ManualDispatcher]:
    disp = ManualDispatcher()
    store = TrustStore(tmp_path / "trusted.json").load()
    app = SimpleNamespace(
        runtime=None,
        dispatcher=disp,
        settings=SimpleNamespace(
            get=lambda key, default=None: (
                minutes if key == "git.fetch_interval_minutes" else default
            )
        ),
        trust=SimpleNamespace(trusted_root=lambda p: store.trusted_root(p)),
        windows=[],
        show_error=lambda msg: None,
    )
    return RepoHub(cast(Any, app)), store, disp


def _add(hub: RepoHub, root: Path) -> RepoState:
    repo = SimpleNamespace(root=root, fetch=lambda: f"fetch {root.name}")
    st = RepoState(hub, cast(Any, repo))
    hub.repos[str(root)] = st
    return st


def test_scheduled_fetch_skips_an_untrusted_repository(tmp_path: Path) -> None:
    hub, store, _disp = _hub(tmp_path, minutes=5)
    good, bad = tmp_path / "good", tmp_path / "bad"
    store.trust(good)
    fetched: list[str] = []
    hub.run = lambda st, coro, **kw: fetched.append(coro)  # type: ignore[method-assign]
    _add(hub, good)
    _add(hub, bad)
    assert hub.is_trusted(hub.repos[str(good)]) and not hub.is_trusted(hub.repos[str(bad)])
    hub._schedule_fetch()
    assert hub._fetch_timer is not None  # armed: interval > 0
    hub._fetch_all()
    assert fetched == ["fetch good"]  # the untrusted one is left alone
    assert hub._fetch_timer is not None  # and the next round is armed
    hub.shutdown()


def test_trusting_the_folder_lets_the_next_round_fetch_it(tmp_path: Path) -> None:
    hub, store, _disp = _hub(tmp_path, minutes=5)
    root = tmp_path / "repo"
    fetched: list[str] = []
    hub.run = lambda st, coro, **kw: fetched.append(coro)  # type: ignore[method-assign]
    _add(hub, root)
    hub._fetch_all()
    assert fetched == []
    store.trust(tmp_path)  # the folder (a parent of the repository) is trusted now
    hub._fetch_all()
    assert fetched == ["fetch repo"]
    hub.shutdown()


def test_no_interval_means_no_timer(tmp_path: Path) -> None:
    hub, _store, _disp = _hub(tmp_path, minutes=0)
    _add(hub, tmp_path / "r")
    hub._schedule_fetch()
    assert hub._fetch_timer is None
