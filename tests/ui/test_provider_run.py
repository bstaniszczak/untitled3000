"""Hover / definition providers without windows (API 1.2.0): :class:`ProviderRun`
(``ui/plugins/providers.py``) driven by a ``ManualDispatcher`` + a real ``AsyncRuntime``,
the registry (selectors, order, disposal, validation) and the plugin host's part (the
Plugins log, ``ctx.hover_provider`` on a runtime). The popup and the jump are in
``test_providers_gui.py`` (GUI)."""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from untitled3000 import api
from untitled3000.core.async_bridge import AsyncRuntime, ManualDispatcher
from untitled3000.core.providers import make_selector
from untitled3000.ui.plugins.host import PluginHost
from untitled3000.ui.plugins.providers import (
    Answer,
    ProviderEntry,
    ProviderRegistry,
    ProviderRun,
    check_completions,
    check_definitions,
    check_hover,
)


@pytest.fixture(scope="module")
def runtime() -> Iterator[AsyncRuntime]:
    rt = AsyncRuntime("test-provider-run").start()
    yield rt
    rt.shutdown()


class FakeRuntime:
    """The bits of a ``PluginRuntime`` a provider run touches."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.stopped = False
        self.subscriptions = api.Subscriptions()

    def view(self, ed: Any) -> Any:
        return ed


_seq = iter(range(1, 10_000))


def entry(
    name: str, fn: Callable[..., Any], kind: str = "hover", timeout_s: float = 1.0
) -> ProviderEntry:
    return ProviderEntry(
        cast(Any, FakeRuntime(name)), cast(Any, kind), fn, make_selector(), timeout_s, next(_seq)
    )


class Harness:
    def __init__(self, runtime: AsyncRuntime, entries: list[ProviderEntry]) -> None:
        self.disp = ManualDispatcher()
        self.results: list[list[Answer]] = []
        self.skips: list[tuple[str, str]] = []
        self.slow: list[str] = []
        self.calls: list[str] = []
        self.clock_now = 0.0

        def call(e: ProviderEntry) -> Any:
            self.calls.append(e.plugin)
            return e.fn("view", 7)

        self.run = ProviderRun(
            entries,
            call,
            runtime=runtime,
            dispatcher=self.disp,
            on_done=self.results.append,
            on_skip=lambda e, why, exc: self.skips.append((e.plugin, why)),
            on_slow=lambda e, ms: self.slow.append(e.plugin),
        )

    def settle(self, until: Callable[[], bool], timeout: float = 5.0) -> None:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            self.disp.run_pending()
            if until():
                return
            time.sleep(0.002)
        raise AssertionError("condition not reached")

    def values(self) -> list[Any]:
        assert len(self.results) == 1
        return [(a.entry.plugin, a.value) for a in self.results[0]]


# -- ProviderRun ---------------------------------------------------------------------------
def test_sync_providers_answer_at_once(runtime: AsyncRuntime) -> None:
    h = Harness(
        runtime,
        [
            entry("a", lambda v, p: api.Hover(f"{v}@{p}")),
            entry("b", lambda v, p: None),
        ],
    )
    h.run.start()
    assert h.run.done and h.values() == [("a", api.Hover("view@7"))]


def test_no_providers_finish_at_once(runtime: AsyncRuntime) -> None:
    h = Harness(runtime, [])
    h.run.start()
    assert h.results == [[]]


def test_async_provider_runs_off_the_gui_thread(runtime: AsyncRuntime) -> None:
    seen: list[bool] = []

    async def work() -> api.Hover:
        seen.append(threading.current_thread() is threading.main_thread())
        await asyncio.sleep(0)
        return api.Hover("**from the loop**")

    h = Harness(runtime, [entry("a", lambda v, p: work()), entry("b", lambda v, p: api.Hover("x"))])
    h.run.start()
    assert not h.run.done  # nothing waits on the GUI thread
    h.settle(lambda: h.run.done)
    assert h.values() == [("a", api.Hover("**from the loop**")), ("b", api.Hover("x"))]
    assert seen == [False]


def test_errors_and_wrong_results_are_skipped(runtime: AsyncRuntime) -> None:
    def broken(v: Any, p: int) -> Any:
        raise LookupError("no such route")

    async def fails() -> Any:
        raise RuntimeError("jira is down")

    h = Harness(
        runtime,
        [
            entry("broken", broken),
            entry("fails", lambda v, p: fails()),
            entry("text", lambda v, p: "plain text"),
            entry("ok", lambda v, p: api.Hover("fine")),
        ],
    )
    h.run.start()
    h.settle(lambda: h.run.done)
    assert h.values() == [("ok", api.Hover("fine"))]
    assert sorted(h.skips) == [
        ("broken", "no such route"),
        ("fails", "jira is down"),
        ("text", "returned str, not an api.Hover or None"),
    ]


def test_timeout_cancels_the_coroutine(runtime: AsyncRuntime) -> None:
    started, cancelled = threading.Event(), threading.Event()

    async def slow() -> api.Hover:
        started.set()
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return api.Hover("too late")

    h = Harness(
        runtime,
        [entry("slow", lambda v, p: slow(), timeout_s=1.5), entry("q", lambda v, p: None)],
    )
    h.run.start()
    assert started.wait(5)
    h.disp.advance(1.4)
    assert not h.run.done
    h.disp.advance(0.2)
    assert h.run.done and h.values() == []
    assert h.skips == [("slow", "timed out after 1.5 s")]
    assert cancelled.wait(5)


def test_providers_run_side_by_side(runtime: AsyncRuntime) -> None:
    """Two slow providers share the time: both are asked before either answers."""
    release = threading.Event()

    async def wait(text: str) -> api.Hover:
        while not release.is_set():
            await asyncio.sleep(0.005)
        return api.Hover(text)

    h = Harness(runtime, [entry("a", lambda v, p: wait("A")), entry("b", lambda v, p: wait("B"))])
    h.run.start()
    assert h.calls == ["a", "b"] and not h.run.done
    release.set()
    h.settle(lambda: h.run.done)
    assert h.values() == [("a", api.Hover("A")), ("b", api.Hover("B"))]


def test_cancel_drops_late_answers(runtime: AsyncRuntime) -> None:
    async def quick() -> api.Hover:
        await asyncio.sleep(0.01)
        return api.Hover("x")

    h = Harness(runtime, [entry("q", lambda v, p: quick())])
    h.run.start()
    h.run.cancel()
    time.sleep(0.05)
    h.disp.advance(10)
    assert h.run.done and h.results == [] and h.skips == []


def test_stopped_plugin_is_not_asked(runtime: AsyncRuntime) -> None:
    e = entry("gone", lambda v, p: api.Hover("x"))
    e.runtime.stopped = True
    h = Harness(runtime, [e])
    h.run.start()
    assert h.calls == [] and h.results == [[]]


def test_answer_of_a_plugin_stopped_meanwhile_is_dropped(runtime: AsyncRuntime) -> None:
    async def later() -> api.Hover:
        await asyncio.sleep(0.01)
        return api.Hover("x")

    e = entry("p", lambda v, p: later())
    h = Harness(runtime, [e])
    h.run.start()
    e.runtime.stopped = True
    h.settle(lambda: h.run.done)
    assert h.values() == []


def test_slow_sync_provider_is_reported(runtime: AsyncRuntime) -> None:
    def slow(v: Any, p: int) -> None:
        time.sleep(0.06)

    h = Harness(runtime, [entry("slow", slow), entry("fast", lambda v, p: None)])
    h.run.start()
    assert h.slow == ["slow"]


def test_definitions_are_checked(runtime: AsyncRuntime) -> None:
    loc = api.Location(Path("/p/views.py"), 3, 4, "user_list")
    h = Harness(
        runtime,
        [
            entry("one", lambda v, p: loc, kind="definition"),
            entry(
                "list", lambda v, p: [loc, api.Location(cast(Any, "/p/a.py"), 0)], kind="definition"
            ),
            entry("empty", lambda v, p: [], kind="definition"),
            entry("bad", lambda v, p: [("/p/a.py", 1)], kind="definition"),
        ],
    )
    h.run.start()
    assert h.values() == [
        ("one", (loc,)),
        ("list", (loc, api.Location(Path("/p/a.py"), 0))),
    ]
    assert h.skips == [("bad", "returned a tuple in the list, not an api.Location")]


@pytest.mark.parametrize(
    ("value", "why"),
    [
        (api.Hover(cast(Any, 3)), "Hover.markdown is int, not a str"),
        (api.Hover("x", cast(Any, (1, 2))), "Hover.region is tuple, not an api.Region"),
    ],
)
def test_check_hover(value: Any, why: str) -> None:
    with pytest.raises(TypeError, match=why):
        check_hover(value)
    assert check_hover(api.Hover("x", api.Region(1, 3))) == api.Hover("x", api.Region(1, 3))


@pytest.mark.parametrize(
    "value",
    [
        "a.py",
        3,
        [api.Location(Path("a.py"), -1)],
        [api.Location(Path("a.py"), cast(Any, True))],
        [api.Location(cast(Any, 3), 1)],
        [api.Location(Path("a.py"), 1, 0, cast(Any, 5))],
    ],
)
def test_check_definitions_refuses(value: Any) -> None:
    with pytest.raises(TypeError):
        check_definitions(value)


# -- the registry --------------------------------------------------------------------------
def _add(reg: ProviderRegistry, name: str, kind: str = "hover", **kw: Any) -> api.Disposable:
    return reg.add(
        cast(Any, FakeRuntime(name)),
        cast(Any, kind),
        kw.pop("fn", lambda v, p: None),
        timeout=kw.pop("timeout", 1.0),
        **kw,
    )


def _names(reg: ProviderRegistry, kind: str, path: str | None, syntax: str = "python") -> list:
    entries = reg.matching(
        cast(Any, kind),
        syntax=syntax,
        path=Path(path) if path else None,
        root=Path("/proj"),
        case_sensitive=True,
    )
    return [e.plugin for e in entries]


def test_registry_selects_and_orders() -> None:
    changes: list[str] = []
    reg = ProviderRegistry(changes.append)
    _add(reg, "zeta")
    _add(reg, "alpha", syntaxes=["python"])
    _add(reg, "django_map", globs=["urls.py", "templates/**/*.html"])
    _add(reg, "html_only", syntaxes=["html"])
    d = _add(reg, "defs", kind="definition")
    assert _names(reg, "hover", "/proj/app/urls.py") == ["alpha", "django_map", "zeta"]
    assert _names(reg, "hover", "/proj/templates/a/b.html", "html") == [
        "django_map",
        "html_only",
        "zeta",
    ]
    assert _names(reg, "hover", None) == ["alpha", "zeta"]  # untitled: no glob matches
    assert _names(reg, "definition", "/proj/x.py") == ["defs"]
    assert reg.has("definition")
    d.dispose()
    d.dispose()  # a second time does nothing
    assert not reg.has("definition")
    assert changes == ["hover"] * 4 + ["definition", "definition"]


def test_registry_skips_stopped_plugins() -> None:
    reg = ProviderRegistry()
    _add(reg, "a")
    reg.entries[0].runtime.stopped = True
    assert _names(reg, "hover", "/proj/a.py") == [] and not reg.has("hover")


@pytest.mark.parametrize(
    ("kw", "error"),
    [
        ({"syntaxes": "python"}, TypeError),
        ({"syntaxes": ["python", 3]}, TypeError),
        ({"globs": []}, ValueError),
        ({"globs": [""]}, ValueError),
        ({"timeout": 0}, ValueError),
        ({"timeout": "1"}, ValueError),
        ({"fn": "nope"}, TypeError),
    ],
)
def test_registry_validates(kw: dict[str, Any], error: type) -> None:
    reg = ProviderRegistry()
    with pytest.raises(error):
        _add(reg, "p", **kw)
    assert reg.entries == []


# -- the host ------------------------------------------------------------------------------
@pytest.fixture
def host(tmp_path: Path, runtime: AsyncRuntime) -> PluginHost:
    from untitled3000.core.settings import Settings

    app = SimpleNamespace(
        paths=SimpleNamespace(data_dir=tmp_path, plugins_dir=tmp_path / "plugins"),
        settings=Settings(),
        runtime=runtime,
        dispatcher=ManualDispatcher(),
        windows=[],
    )
    return PluginHost(cast(Any, app), builtin_dir=tmp_path / "none")


def _ed(path: str | None, syntax: str = "python") -> Any:
    return SimpleNamespace(buffer=SimpleNamespace(syntax=syntax, path=Path(path) if path else None))


def test_host_without_providers_is_free(host: PluginHost) -> None:
    assert host.provider_hub.entries("hover", _ed("/p/a.py"), None) == []
    assert host.provider_hub._registry is None  # nothing created, nothing imported


def test_host_logs_skips_and_slow_calls(host: PluginHost) -> None:
    def broken(v: Any, p: int) -> Any:
        raise ValueError("bad route table")

    def slow(v: Any, p: int) -> None:
        time.sleep(0.06)

    host.provider_hub.add(cast(Any, FakeRuntime("broken")), "hover", broken, **_free())
    host.provider_hub.add(cast(Any, FakeRuntime("slow")), "hover", slow, **_free())
    ed = _ed("/p/a.py")
    entries = host.provider_hub.entries("hover", ed, Path("/p"))
    done: list[list[Answer]] = []
    host.provider_hub.run(entries, ed, 3, done.append).start()
    assert done == [[]]
    text = host.log.text()
    assert "hover provider skipped: bad route table" in text
    assert "hover provider took" in text and "return an awaitable" in text


def _free() -> dict[str, Any]:
    return {"syntaxes": None, "globs": None, "timeout": 1.0}


def test_host_resyncs_windows_once_per_burst(host: PluginHost) -> None:
    calls: list[str] = []
    frame = SimpleNamespace(lsp=SimpleNamespace(plugin_hover_changed=lambda: calls.append("x")))
    host.app.windows.append(cast(Any, frame))
    host.provider_hub.add(cast(Any, FakeRuntime("a")), "hover", lambda v, p: None, **_free())
    host.provider_hub.add(cast(Any, FakeRuntime("b")), "hover", lambda v, p: None, **_free())
    host.provider_hub.add(cast(Any, FakeRuntime("c")), "definition", lambda v, p: None, **_free())
    cast(Any, host.app.dispatcher).run_pending()
    assert calls == ["x"]


def test_runtime_registers_into_its_subscriptions(host: PluginHost, tmp_path: Path) -> None:
    from untitled3000.ui.plugins.host import PluginRecord
    from untitled3000.ui.plugins.wx_api import PluginRuntime

    rec = PluginRecord("jira", tmp_path, builtin=False)
    rt = PluginRuntime(host, rec)
    rt.hover_provider(lambda v, p: None, globs=["*.py"])
    rt.definition_provider(lambda v, p: None, syntaxes=["python"], timeout=3)
    entries = host.provider_hub.registry.entries
    assert [(e.kind, e.timeout_s, e.label) for e in entries] == [
        ("hover", 1.0, "jira"),
        ("definition", 3.0, "jira"),
    ]
    assert len(rt.subscriptions) == 2
    rt.dispose()
    assert host.provider_hub.registry.entries == []
    with pytest.raises(RuntimeError):
        rt.hover_provider(lambda v, p: None)


# -- completion providers (API 1.3.0) ------------------------------------------------------
def test_completions_are_checked_and_answer_one_by_one(runtime: AsyncRuntime) -> None:
    items = [api.CompletionItem("users", "class", detail="table"), api.CompletionItem("uid")]

    async def later() -> list[api.CompletionItem]:
        await asyncio.sleep(0.01)
        return [api.CompletionItem("orders")]

    h = Harness(
        runtime,
        [
            entry("sync", lambda v, p: items, kind="completion"),
            entry("async", lambda v, p: later(), kind="completion"),
            entry("empty", lambda v, p: [], kind="completion"),
            entry("bad", lambda v, p: ["users"], kind="completion"),
        ],
    )
    arrived: list[str] = []
    h.run.on_answer = lambda a: arrived.append(a.entry.plugin)
    h.run.start()
    assert arrived == ["sync"] and not h.run.done  # the fast one does not wait
    h.settle(lambda: h.run.done)
    assert arrived == ["sync", "async"]
    assert h.values() == [("sync", tuple(items)), ("async", (api.CompletionItem("orders"),))]
    assert h.skips == [("bad", "returned a str in the list, not an api.CompletionItem")]


@pytest.mark.parametrize(
    ("value", "why"),
    [
        ("users", "returned str"),
        (api.CompletionItem("x"), "returned CompletionItem"),
        ([api.CompletionItem("")], "label must be a non-empty str"),
        ([api.CompletionItem(cast(Any, 3))], "label must be a non-empty str"),
        ([api.CompletionItem("x", cast(Any, "table"))], "kind 'table' is not one of"),
        ([api.CompletionItem("x", detail=cast(Any, 1))], "detail is int"),
        ([api.CompletionItem("x", documentation=cast(Any, b"d"))], "documentation is bytes"),
        ([api.CompletionItem("x", insert_text=cast(Any, 1))], "insert_text is int"),
        ([api.CompletionItem("x", sort_text=cast(Any, 1))], "sort_text is int"),
        ([api.CompletionItem("x", filter_text=cast(Any, 1))], "filter_text is int"),
        ([api.CompletionItem("x", replace=cast(Any, (1, 2)))], "replace must be an api.Region"),
        ([api.CompletionItem("x", replace=api.Region(-1, 2))], "replace must be an api.Region"),
    ],
)
def test_check_completions_refuses(value: Any, why: str) -> None:
    with pytest.raises(TypeError, match=why):
        check_completions(value)


def test_check_completions_accepts_and_caps() -> None:
    from untitled3000.core.plugin_completion import MAX_COMPLETION_ITEMS

    assert check_completions(None) is None and check_completions([]) is None
    item = api.CompletionItem("x", "keyword", "d", "doc", "x()", api.Region(3, 1), "0", "xx")
    assert check_completions((item,)) == (item,)
    many = [api.CompletionItem(f"t{i}") for i in range(MAX_COMPLETION_ITEMS + 10)]
    got = check_completions(many)
    assert got is not None and len(got) == MAX_COMPLETION_ITEMS


def test_every_completion_kind_has_a_badge() -> None:
    from untitled3000.core.completion import CompletionItemKind, kind_label

    assert tuple(kind_label(int(k)) for k in CompletionItemKind) == api.COMPLETION_KINDS


def test_registry_keeps_trigger_characters() -> None:
    reg = ProviderRegistry()
    _add(reg, "sql", kind="completion", trigger_characters=[".", " ", "."])
    _add(reg, "hover", kind="hover")
    assert [e.trigger_characters for e in reg.entries] == [(".", " "), ()]
    assert _names(reg, "completion", "/proj/a.sql") == ["sql"]
    with pytest.raises(TypeError):
        _add(reg, "bad", kind="completion", trigger_characters=".")
    with pytest.raises(ValueError):
        _add(reg, "bad", kind="completion", trigger_characters=["->"])
    assert len(reg.entries) == 2


def test_host_logs_a_completion_provider_once_per_trouble(host: PluginHost) -> None:
    calls = {"n": 0}

    def broken(v: Any, p: int) -> Any:
        calls["n"] += 1
        raise ValueError(f"backend gone #{calls['n']}")

    host.provider_hub.add(cast(Any, FakeRuntime("sql")), "completion", broken, **_free())
    host.provider_hub.add(
        cast(Any, FakeRuntime("wrong")), "completion", lambda v, p: "x", **_free()
    )
    ed = _ed("/p/a.sql", "sql")
    entries = host.provider_hub.entries("completion", ed, Path("/p"))
    for _ in range(3):
        host.provider_hub.run(entries, ed, 3, lambda answers: None).start()
    text = host.log.text()
    assert text.count("completion provider skipped (logged once): backend gone #1") == 1
    assert "#2" not in text and "#3" not in text
    assert text.count("returned str, not a list of api.CompletionItem") == 1
    e = entries[0]
    host.provider_hub.note(e, "replace", "region off the line")
    host.provider_hub.note(e, "replace", "region off the line")
    assert host.log.text().count("region off the line") == 1


def test_runtime_registers_a_completion_provider(host: PluginHost, tmp_path: Path) -> None:
    from untitled3000.ui.plugins.host import PluginRecord
    from untitled3000.ui.plugins.wx_api import PluginRuntime

    rt = PluginRuntime(host, PluginRecord("sql", tmp_path, builtin=False))
    d = rt.completion_provider(lambda v, p: None, syntaxes=["sql"], trigger_characters=["."])
    (e,) = host.provider_hub.registry.entries
    assert (e.kind, e.timeout_s, e.trigger_characters) == ("completion", 1.0, (".",))
    with pytest.raises(ValueError):
        rt.completion_provider(lambda v, p: None, timeout=0)
    d.dispose()
    assert host.provider_hub.registry.entries == []
    rt.dispose()
    with pytest.raises(RuntimeError):
        rt.completion_provider(lambda v, p: None)
