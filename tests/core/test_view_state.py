"""Plugins' per-tab state (``core/view_state.py``, Plugin API 1.2.0) and how the session keeps
it (``ViewState.plugin_state``). The rules as data: ``tests/vectors/view_state``."""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest

from untitled3000.core.buffer import Buffer
from untitled3000.core.session import GroupState, Session, SessionStore, ViewState
from untitled3000.core.textfile import TextFormat
from untitled3000.core.view_state import (
    MAX_STATE_BYTES,
    check_state,
    get_state,
    keep_plugins,
    set_state,
)


def test_check_state_copies_and_normalises() -> None:
    obj = {"a": (1, 2), "b": {"c": [3]}}
    out = check_state(obj)
    assert out == {"a": [1, 2], "b": {"c": [3]}}
    obj["b"]["c"].append(4)  # the stored copy does not change with the plugin's dict
    assert out["b"]["c"] == [3]


@pytest.mark.parametrize(
    "bad",
    [
        {"x": math.nan},
        {"x": {1, 2}},
        {"x": object()},
        {"x": {1: "int key"}},
        {"x": [{2: "nested int key"}]},
    ],
)
def test_check_state_rejects_what_is_not_json(bad: dict[str, object]) -> None:
    with pytest.raises(TypeError, match="not JSON data"):
        check_state(bad)


def test_check_state_limit() -> None:
    check_state({"a": "x" * (MAX_STATE_BYTES - 8)})  # {"a":"…"} = 8 bytes around it
    with pytest.raises(ValueError, match="larger than"):
        check_state({"a": "x" * (MAX_STATE_BYTES - 7)})


def test_get_state_is_a_copy() -> None:
    states = set_state({}, "sql", {"conn": {"name": "dev"}})
    got = get_state(states, "sql")
    got["conn"]["name"] = "prod"
    assert get_state(states, "sql") == {"conn": {"name": "dev"}}
    assert get_state(states, "other") == {}


def test_keep_plugins() -> None:
    states = {"a": {"x": 1}, "b": {"y": 2}}
    assert keep_plugins(states, lambda p: p == "b") == {"b": {"y": 2}}


def test_buffer_starts_without_state() -> None:
    assert Buffer().plugin_state == {}


def test_session_keeps_plugin_state(tmp_path: Path) -> None:
    store = SessionStore(tmp_path)
    plain = ViewState(path=tmp_path / "a.py")
    untitled = ViewState(
        untitled_id="3",
        dirty=False,
        buffer_id="b7",
        plugin_state={"sql_client": {"connection": "dev", "limit": 100}},
    )
    session = Session(project_root=tmp_path, groups=[GroupState([plain, untitled], 1)])
    store.save(session, {"b7": ("", TextFormat())})
    raw = json.loads((store.dir_for(tmp_path) / "session.json").read_text(encoding="utf-8"))
    tabs = raw["groups"][0]["tabs"]
    assert "plugin_state" not in tabs[0]  # nothing kept: the field is left out
    assert tabs[1]["plugin_state"] == {"sql_client": {"connection": "dev", "limit": 100}}
    loaded, buffers = store.load(tmp_path)
    a, b = loaded.groups[0].tabs
    assert a.plugin_state == {}
    assert b.plugin_state == {"sql_client": {"connection": "dev", "limit": 100}}
    assert not b.dirty  # an empty untitled tab kept for its state is not unsaved work
    assert buffers["b7"][0] == ""


def test_session_drops_bad_plugin_state(tmp_path: Path) -> None:
    d = ViewState.from_json({"path": "x.py", "plugin_state": {"Bad": {"a": 1}, "ok": [1]}})
    assert d.plugin_state == {}
    d = ViewState.from_json({"path": "x.py", "plugin_state": "nope"})
    assert d.plugin_state == {}
