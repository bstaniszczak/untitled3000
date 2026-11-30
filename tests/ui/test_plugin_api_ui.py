"""Plugin API 1.1.0 additions in the real editor, through a plugin's runtime (the built-in
``line_tools`` plugin's ``ctx``): context keys (``ctx.set_context``).

The fixture plugin using all of them through its manifest (key bindings gated by its own
context keys): ``test_plugin_modal.py``."""

from __future__ import annotations

import sys
from typing import Any

import pytest

from tests.ui.conftest import pump


@pytest.fixture
def host(u3k: Any) -> Any:
    h = u3k.app.plugins
    h.start(defer=False)
    yield h
    h.shutdown()
    for mod in [m for m in sys.modules if m.startswith("u3k_plugins")]:
        del sys.modules[mod]


@pytest.fixture
def rt(host: Any) -> Any:
    """The ``ctx`` of an active plugin (``line_tools``)."""
    assert host.activate("line_tools")
    return host.records["line_tools"].runtime


# -- context keys --------------------------------------------------------------------------------
def test_set_context_global_and_per_view(host: Any, rt: Any, u3k: Any) -> None:
    a, b = u3k.new_file(), u3k.new_file()
    rt.set_context("line_tools.on", True)
    rt.set_context("line_tools.mode", "insert", view=rt.view(a))
    rt.set_context("line_tools.mode", "normal", view=rt.view(b))
    keys = host.ui.context_keys
    assert keys(u3k, a) == {"line_tools.on": True, "line_tools.mode": "insert"}
    assert keys(u3k, b) == {"line_tools.on": True, "line_tools.mode": "normal"}
    # the focus outside the editors: the active tab's values
    assert keys(u3k, None)["line_tools.mode"] == ("normal" if u3k.active_view() is b else "insert")
    assert u3k.context_keys()["line_tools.on"] is True  # merged into the window's keys
    rt.set_context("line_tools.on", None)
    assert "line_tools.on" not in keys(u3k, a)
    # closing a tab forgets its values
    assert u3k.close_view(b)
    assert pump(lambda: "line_tools.mode" not in host.ui.context.keys(b.buffer.id))
    assert keys(u3k, a)["line_tools.mode"] == "insert"


def test_set_context_rejects_foreign_keys_and_values(rt: Any, u3k: Any) -> None:
    with pytest.raises(ValueError, match=r"must start with 'line_tools.'"):
        rt.set_context("vim.mode", "normal")
    with pytest.raises(ValueError):
        rt.set_context("line_tools", True)
    with pytest.raises(ValueError, match="value"):
        rt.set_context("line_tools.modes", ["a"])
    with pytest.raises(TypeError):
        rt.set_context("line_tools.mode", "x", view=u3k.new_file())  # not an api.View


def test_context_keys_go_when_the_plugin_stops(host: Any, rt: Any, u3k: Any) -> None:
    ed = u3k.new_file()
    rt.set_context("line_tools.on", True)
    rt.set_context("line_tools.mode", "insert", view=rt.view(ed))
    host.deactivate("line_tools")
    assert host.ui.context_keys(u3k, ed) == {}
    assert not host.ui.context
    rt.set_context("line_tools.on", True)  # a stopped runtime is ignored
    assert not host.ui.context
