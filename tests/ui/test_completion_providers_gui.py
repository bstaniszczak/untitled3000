"""Completion providers in the real editor (API 1.3.0): a plugin runtime registers a
provider (an SQL-like demo: table names from a "backend"); its items show in the
completion popup — alone in files without a language server, merged with a (fake) server's
list otherwise — filter while typing, insert on accept and are dropped when the caret
leaves the word. The pure rules: tests/core/test_plugin_completion.py; the run without
windows: test_provider_run.py."""

from __future__ import annotations

import asyncio
import concurrent.futures
import threading
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.ui.conftest import pump
from untitled3000 import api

pytestmark = pytest.mark.gui

TABLES = {"users": 3, "user_roles": 5, "orders": 12}


def _view(frame: Any, tmp_path: Path, text: str, name: str) -> Any:
    p = tmp_path / name
    p.write_bytes(text.encode("utf-8"))
    frame.open_file(p)
    assert pump(lambda: frame.find_view(p.resolve()) is not None)
    view = frame.find_view(p.resolve())
    frame.focus_view(view)
    assert pump(lambda: frame.active_view() is view)
    return view


@pytest.fixture
def plugin(u3k: Any, tmp_path: Path) -> Iterator[Any]:
    """A running plugin ``sql`` (its runtime, as ``activate`` would get it)."""
    from untitled3000.ui.plugins.host import PluginRecord
    from untitled3000.ui.plugins.wx_api import PluginRuntime

    rt = PluginRuntime(u3k.app.plugins, PluginRecord("sql", tmp_path / "sql", builtin=False))
    yield rt
    rt.dispose()


def _tables(view: api.View, pos: int) -> list[api.CompletionItem]:
    return [
        api.CompletionItem(name, "class", detail="table", documentation=f"**{n}** columns")
        for name, n in TABLES.items()
    ]


def _type(frame: Any, view: Any, text: str) -> None:
    """Type ``text`` at the caret as the keyboard would (the editor's typed-character hook)."""
    for ch in text:
        view.AddText(ch)
        frame.lsp.char_typed(view, ord(ch))
        frame.lsp.caret_moved(view)


def _labels(feats: Any) -> list[str]:
    popup = feats.popup()
    return [r.label for r in popup.rows] if feats.completion_visible() else []


def _fake_lsp(labels: list[str], triggers: frozenset[str] = frozenset()) -> Any:
    """A ``ViewDoc`` stand-in whose server answers completions at once."""
    asked: list[dict[str, Any]] = []

    def completion(uri: str, pos: Any, context: Any) -> concurrent.futures.Future[Any]:
        asked.append(context)
        fut: concurrent.futures.Future[Any] = concurrent.futures.Future()
        fut.set_result({"items": [{"label": x, "sortText": f"0{x}"} for x in labels]})
        return fut

    def resolve(item: Any) -> concurrent.futures.Future[Any]:
        raise AssertionError("a plugin's item must never be resolved by the server")

    manager = SimpleNamespace(
        completion=completion,
        completion_resolve=resolve,
        trigger_characters=lambda lang: (triggers, frozenset()),
        signature_help=lambda *a: concurrent.futures.Future(),
    )
    project = SimpleNamespace(starting=lambda: [])
    return SimpleNamespace(
        manager=manager, uri="file:///fake.sql", project=project, language="sql", asked=asked
    )


# -- without a language server -------------------------------------------------------------
def test_typing_a_word_shows_the_plugins_items(u3k: Any, tmp_path: Path, plugin: Any) -> None:
    calls: list[int] = []

    def tables(view: api.View, pos: int) -> list[api.CompletionItem]:
        calls.append(pos)
        return _tables(view, pos)

    plugin.completion_provider(tables, globs=["*.sql"])
    view = _view(u3k, tmp_path, "select * from \n", "q.sql")
    view.GotoPos(len("select * from "))
    feats = u3k.lsp.features
    _type(u3k, view, "u")
    assert pump(lambda: sorted(_labels(feats)) == ["user_roles", "users"])
    assert calls == [len("select * from u")]
    assert u3k.context_keys()["completion_visible"]
    _type(u3k, view, "ser_")  # typing on filters, the provider is not asked again
    assert pump(lambda: _labels(feats) == ["user_roles"])
    assert calls == [len("select * from u")]
    row = feats.popup().selected_row()
    assert row is not None and row.kind == "class" and row.detail == "table"
    feats.completion_accept()
    assert view.GetLine(0).rstrip("\n") == "select * from user_roles"
    assert not feats.completion_visible()


def test_the_documentation_names_the_plugin(u3k: Any, tmp_path: Path, plugin: Any) -> None:
    plugin.completion_provider(_tables)
    view = _view(u3k, tmp_path, "\n", "q.sql")
    feats = u3k.lsp.features
    assert u3k.run_command("lsp.complete")
    assert pump(lambda: _labels(feats) == ["orders", "user_roles", "users"])
    assert pump(lambda: feats.popup().doc.IsShown())
    assert feats.popup().doc.GetValue() == "table\n12 columns\n— sql"
    assert view is u3k.active_view()


def test_no_provider_and_no_server_says_so(u3k: Any, tmp_path: Path, plugin: Any) -> None:
    plugin.completion_provider(_tables, globs=["*.sql"])
    _view(u3k, tmp_path, "x\n", "notes.txt")
    assert u3k.run_command("lsp.complete")
    assert u3k.status.GetStatusText(0) == "No language server for this tab"
    assert not u3k.lsp.features.completion_visible()


def test_empty_answers_say_so_on_the_command(u3k: Any, tmp_path: Path, plugin: Any) -> None:
    plugin.completion_provider(lambda v, p: [])
    _view(u3k, tmp_path, "x\n", "notes.txt")
    assert u3k.run_command("lsp.complete")
    assert u3k.status.GetStatusText(0) == "No completions"


def test_trigger_characters_ask_only_their_providers(u3k: Any, tmp_path: Path, plugin: Any) -> None:
    asked: list[str] = []

    def columns(view: api.View, pos: int) -> list[api.CompletionItem]:
        asked.append("columns")
        return [api.CompletionItem("id", "field"), api.CompletionItem("name", "field")]

    def tables(view: api.View, pos: int) -> list[api.CompletionItem]:
        asked.append("tables")
        return _tables(view, pos)

    plugin.completion_provider(columns, trigger_characters=["."])
    plugin.completion_provider(tables)
    view = _view(u3k, tmp_path, "select users\n", "q.sql")
    view.GotoPos(len("select users"))
    feats = u3k.lsp.features
    _type(u3k, view, ".")
    assert pump(lambda: _labels(feats) == ["id", "name"])
    assert asked == ["columns"]
    _type(u3k, view, "n")
    assert pump(lambda: _labels(feats) == ["name"])
    feats.completion_accept()
    assert view.GetLine(0).rstrip("\n") == "select users.name"
    _type(u3k, view, " ")  # neither a word character nor a trigger: nothing is asked
    assert not feats.completion_visible() and asked == ["columns"]


def test_replace_region_covers_the_quoted_word(u3k: Any, tmp_path: Path, plugin: Any) -> None:
    def quoted(view: api.View, pos: int) -> list[api.CompletionItem]:
        line = view.line_region(view.line_of(pos))
        start = view.substr(line).rindex('"') + line.begin
        end = line.end  # the rest of the line: '"us|_old' → the whole quoted word
        return [api.CompletionItem('"user roles"', replace=api.Region(start, end))]

    plugin.completion_provider(quoted)
    view = _view(u3k, tmp_path, 'select ż "us_old\n', "q.sql")
    view.GotoPos(len('select ż "us'.encode()))
    feats = u3k.lsp.features
    assert u3k.run_command("lsp.complete")
    assert pump(lambda: _labels(feats) == ['"user roles"'])
    _type(u3k, view, "e")  # typed on: the part after the caret is still replaced
    assert pump(lambda: _labels(feats) == ['"user roles"'])
    feats.completion_accept()
    assert view.GetLine(0).rstrip("\n") == 'select ż "user roles"'
    assert view.GetCurrentPos() == view.GetLineEndPosition(0)


def test_snippet_selects_its_placeholder(u3k: Any, tmp_path: Path, plugin: Any) -> None:
    plugin.completion_provider(
        lambda v, p: [api.CompletionItem("count", "snippet", insert_text="count(${1:column})")]
    )
    view = _view(u3k, tmp_path, "select co\n", "q.sql")
    view.GotoPos(len("select co"))
    feats = u3k.lsp.features
    assert u3k.run_command("lsp.complete")
    assert pump(lambda: _labels(feats) == ["count"])
    feats.completion_accept()
    assert view.GetLine(0).rstrip("\n") == "select count(column)"
    assert view.GetSelectedText() == "column"


def test_bad_replace_region_falls_back_to_the_word(u3k: Any, tmp_path: Path, plugin: Any) -> None:
    plugin.completion_provider(lambda v, p: [api.CompletionItem("users", replace=api.Region(0, 1))])
    view = _view(u3k, tmp_path, "abc\nselect us\n", "q.sql")
    view.GotoPos(view.GetLineEndPosition(1))
    feats = u3k.lsp.features
    assert u3k.run_command("lsp.complete")
    assert pump(lambda: _labels(feats) == ["users"])
    feats.completion_accept()
    assert view.GetLine(1).rstrip("\n") == "select users"
    log = u3k.app.plugins.log.text()
    assert log.count("is not on the caret's line") == 1


# -- asynchronous providers, failures, stale answers ---------------------------------------
def test_async_provider_merges_with_the_language_server(
    u3k: Any, tmp_path: Path, plugin: Any
) -> None:
    release = threading.Event()

    async def from_backend(prefix: str) -> list[api.CompletionItem]:
        while not release.is_set():
            await asyncio.sleep(0.005)
        return [api.CompletionItem(t, "class") for t in TABLES if t.startswith(prefix)]

    plugin.completion_provider(lambda v, p: from_backend("u"), timeout=5)
    view = _view(u3k, tmp_path, "select \n", "q.sql")
    view.GotoPos(len("select "))
    fake = _fake_lsp(["update", "union"])
    view.lsp_doc = fake
    try:
        feats = u3k.lsp.features
        assert u3k.run_command("lsp.complete")
        # the server's items show at once, the plugin's join them when they come (nothing
        # typed: ordered by sort text — the server's "0union", "0update" first)
        assert pump(lambda: _labels(feats) == ["union", "update"])
        release.set()
        assert pump(lambda: _labels(feats) == ["union", "update", "user_roles", "users"])
        rows = feats.popup().rows
        assert [r.payload.source for r in rows] == ["", "", "sql", "sql"]
        assert fake.asked == [{"triggerKind": 1}]
        feats.popup().move(3)  # a plugin's item: no completionItem/resolve
        assert pump(lambda: feats.popup().doc.GetValue().endswith("— sql"))
    finally:
        u3k.lsp.features.completion_cancel()
        view.lsp_doc = None


def test_leaving_the_word_cancels_a_slow_provider(u3k: Any, tmp_path: Path, plugin: Any) -> None:
    started, cancelled = threading.Event(), threading.Event()

    async def slow() -> list[api.CompletionItem]:
        started.set()
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return [api.CompletionItem("too_late")]

    plugin.completion_provider(lambda v, p: slow(), timeout=60)
    view = _view(u3k, tmp_path, "abc\nselect \n", "q.sql")
    view.GotoPos(view.GetLineEndPosition(1))
    feats = u3k.lsp.features
    _type(u3k, view, "t")
    assert started.wait(5)
    view.GotoPos(1)  # another line
    feats.caret_moved(view)
    assert cancelled.wait(5)
    assert not pump(feats.completion_visible, timeout=0.3)
    assert "too_late" not in _labels(feats)


def test_typing_on_keeps_a_slow_answer(u3k: Any, tmp_path: Path, plugin: Any) -> None:
    release = threading.Event()

    async def later() -> list[api.CompletionItem]:
        while not release.is_set():
            await asyncio.sleep(0.005)
        return [api.CompletionItem("users"), api.CompletionItem("orders")]

    plugin.completion_provider(lambda v, p: later(), timeout=5)
    view = _view(u3k, tmp_path, "\n", "q.sql")
    feats = u3k.lsp.features
    _type(u3k, view, "us")  # typed on before the answer: it is filtered by "us"
    release.set()
    assert pump(lambda: _labels(feats) == ["users"])


def test_failing_and_slow_providers_are_skipped_quietly(
    u3k: Any, tmp_path: Path, plugin: Any
) -> None:
    def broken(view: api.View, pos: int) -> list[api.CompletionItem]:
        raise LookupError("backend is down")

    async def never() -> list[api.CompletionItem]:
        await asyncio.sleep(30)
        return []

    plugin.completion_provider(broken)
    plugin.completion_provider(lambda v, p: never(), timeout=0.2)
    plugin.completion_provider(_tables)
    view = _view(u3k, tmp_path, "\n", "q.sql")
    feats = u3k.lsp.features
    for _ in range(2):
        assert u3k.run_command("lsp.complete")
        assert pump(lambda: _labels(feats) == ["orders", "user_roles", "users"])
        assert pump(lambda: "timed out" in u3k.app.plugins.log.text(), timeout=3)
        feats.completion_cancel()
    log = u3k.app.plugins.log.text()
    assert log.count("skipped (logged once): backend is down") == 1
    assert log.count("timed out after 0.2 s") == 1
    assert "backend is down" not in u3k.status.GetStatusText(0)
    assert view is u3k.active_view()


def test_disposed_provider_is_not_asked(u3k: Any, tmp_path: Path, plugin: Any) -> None:
    d = plugin.completion_provider(_tables)
    view = _view(u3k, tmp_path, "\n", "q.sql")
    d.dispose()
    feats = u3k.lsp.features
    _type(u3k, view, "u")
    assert not pump(feats.completion_visible, timeout=0.3)


# -- a demo plugin, installed and activated like any other ---------------------------------
@pytest.fixture
def demo(u3k: Any) -> Iterator[Any]:
    import sys

    from tests.plugin_helpers import copy_fixture
    from untitled3000.core.plugin_store import InstalledPlugin

    host = u3k.app.plugins
    host.start(defer=False)
    copy_fixture("completion_demo", u3k.app.paths.plugins_dir / "completion_demo")
    rec = host.add_user_plugin(InstalledPlugin("completion_demo"))
    assert rec.state == "inactive", rec.error
    yield host
    host.shutdown()
    for mod in [m for m in sys.modules if m.startswith("u3k_plugins")]:
        del sys.modules[mod]


def test_demo_plugin_tables_then_columns_from_its_backend(
    demo: Any, u3k: Any, tmp_path: Path
) -> None:
    import sys

    view = _view(u3k, tmp_path, "select  from users\n", "q.sql")  # activates on_syntax:sql
    assert pump(lambda: demo.records["completion_demo"].state == "active")
    mod = sys.modules["u3k_plugins.completion_demo.main"]
    feats = u3k.lsp.features
    view.GotoPos(len("select "))
    _type(u3k, view, "us")
    assert pump(lambda: sorted(_labels(feats)) == ["user_roles", "users"])
    _type(u3k, view, "ers")
    assert pump(lambda: _labels(feats)[:1] == ["users"])  # the best match first
    popup = feats.popup()
    popup.list.SetSelection(0)  # (the highlight stays on the item chosen before typing on)
    feats.completion_accept()
    _type(u3k, view, ".")  # the trigger: columns, from the "backend" (a coroutine)
    assert pump(lambda: _labels(feats) == ["email", "id", "name"])
    _type(u3k, view, "na")
    assert pump(lambda: _labels(feats) == ["name"])
    feats.completion_accept()
    assert view.GetLine(0).rstrip("\n") == "select users.name from users"
    assert mod.ASKED == ["tables", "columns:users"]
    demo.disable("completion_demo")  # its provider goes with it
    view.GotoPos(view.GetLineEndPosition(0))
    _type(u3k, view, " o")
    assert not pump(feats.completion_visible, timeout=0.3)
