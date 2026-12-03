"""``ctx.is_trusted`` (Plugin API 1.4.0) and the ``trust_changed`` event. Without windows:
``PluginRuntime.is_trusted`` runs on a stub holding the real :class:`WorkspaceTrust`."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from untitled3000 import api
from untitled3000.ui.plugins.wx_api import PluginRuntime
from untitled3000.ui.trust import WorkspaceTrust


def _rt(tmp_path: Path, project: Path | None) -> tuple[Any, WorkspaceTrust]:
    app = SimpleNamespace()
    trust = WorkspaceTrust(app, tmp_path / "data")  # type: ignore[arg-type]
    app.trust = trust
    app.active_window = lambda: SimpleNamespace(project_root=project) if project else None
    return SimpleNamespace(host=SimpleNamespace(app=app)), trust


def _ask(rt: Any, path: Any = None) -> bool:
    return PluginRuntime.is_trusted(rt, path)


def test_is_trusted_cases(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    other = tmp_path / "other"
    rt, trust = _rt(tmp_path, proj)
    assert _ask(rt) is False  # the window's project, not trusted yet
    assert _ask(rt, proj) is False and _ask(rt, str(proj)) is False
    trust.store.trust(proj)
    assert _ask(rt) is True
    assert _ask(rt, str(proj)) is True
    assert _ask(rt, proj / "sub" / "deeper") is True  # inside a trusted folder
    assert _ask(rt, proj / "a.py") is True  # a file: its folder
    assert _ask(rt, other) is False
    assert _ask(rt, other / "a.py") is False  # a loose file in an untrusted folder
    trust.store.untrust(proj)
    assert _ask(rt) is False


def test_is_trusted_without_a_project_or_window(tmp_path: Path) -> None:
    rt, _ = _rt(tmp_path, None)
    assert _ask(rt) is True  # nothing a folder could name


@pytest.mark.parametrize("bad", [1, b"x", ["a"]])
def test_is_trusted_rejects_other_types(tmp_path: Path, bad: Any) -> None:
    rt, _ = _rt(tmp_path, None)
    with pytest.raises(TypeError):
        _ask(rt, bad)


def test_api_declares_trust() -> None:
    assert tuple(int(p) for p in api.VERSION.split(".")) >= (1, 4, 0)
    assert "trust_changed" in api.EVENTS
    assert "is_trusted" in api.PluginContext.__abstractmethods__


def test_trust_change_reaches_plugins_as_an_event(tmp_path: Path) -> None:
    from untitled3000.ui.plugins.host import PluginHost

    seen: list[api.Event] = []
    rt = SimpleNamespace(guard=lambda what, fn, ev: fn(ev))
    host = SimpleNamespace(
        _handlers={"trust_changed": [(rt, seen.append)]},
        _emit=lambda name: PluginHost._emit(host, name),  # type: ignore[arg-type]
    )
    PluginHost.emit_trust_changed(host)  # type: ignore[arg-type]
    assert [e.name for e in seen] == ["trust_changed"]
