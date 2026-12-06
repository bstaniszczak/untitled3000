"""The Claude Code hooks of the agent changes review with fakes (no wx, no window): the
prompt gate awaits a checkpoint before typing, openDiff records a source pre-image, tree
events become notes only while Claude Code of the project is connected and a checkpoint
exists, the turn end takes a ``turn_end`` checkpoint; plus the pure decisions."""

from __future__ import annotations

import asyncio
import concurrent.futures
from pathlib import Path
from typing import Any

from untitled3000.core.agent_changes import Checkpoint
from untitled3000.core.agent_review import prompt_label, should_note, tree_note_paths
from untitled3000.core.watch import Changed, Created, Deleted, Moved, Rescan
from untitled3000.services.terminal.prompt import MIN_TURN_S, TurnWatch
from untitled3000.ui.agent_changes.hooks import AgentHooks

ROOT = Path("C:/proj") if __import__("os").name == "nt" else Path("/proj")


class Runtime:
    def submit(self, coro: Any) -> concurrent.futures.Future[Any]:
        fut: concurrent.futures.Future[Any] = concurrent.futures.Future()
        try:
            fut.set_result(asyncio.run(coro))
        except Exception as e:
            fut.set_exception(e)
        return fut


class Timer:
    def __init__(self, fn: Any) -> None:
        self.fn, self.cancelled = fn, False

    def cancel(self) -> None:
        self.cancelled = True


class Dispatcher:
    def __init__(self) -> None:
        self.timers: list[Timer] = []

    def post(self, fn: Any) -> None:
        fn()

    def call_later(self, _delay: float, fn: Any) -> Timer:
        t = Timer(fn)
        self.timers.append(t)
        return t


class Store:
    def __init__(self, checkpoints: list[Checkpoint] | None = None) -> None:
        self.calls: list[tuple[Any, ...]] = []
        self.cps = checkpoints or []

    async def new_checkpoint(self, root: Any, *, label: str = "", origin: str = "manual") -> Any:
        self.calls.append(("checkpoint", root, label, origin))
        cp = Checkpoint(f"cp-{len(self.calls)}-0123456789ab", 1, str(root), label, origin)  # type: ignore[arg-type]
        self.cps.insert(0, cp)
        return cp

    async def record_pre_image(self, root: Any, path: Any, data: Any, kind: str, **kw: Any) -> bool:
        self.calls.append(("pre", root, path, data, kind, kw.get("as_of_ms")))
        return True

    def note_changed(self, root: Any, *paths: Any, checkpoint_id: str | None = None) -> None:
        self.calls.append(("note", root, tuple(paths)))
        self.noted_at = checkpoint_id

    async def checkpoints(self, root: Any) -> list[Checkpoint]:
        return list(self.cps)


class Settings:
    def __init__(self, enabled: bool = True) -> None:
        self.enabled = enabled
        self.subs: list[Any] = []
        self.values: dict[str, Any] = {}

    def get(self, key: str, default: Any = None) -> Any:
        if key == "agent_changes.enabled":
            return self.enabled
        return self.values.get(key, default)

    def subscribe(self, fn: Any) -> Any:
        self.subs.append(fn)
        return type("D", (), {"dispose": lambda self: None})()

    def set_enabled(self, on: bool) -> None:
        self.enabled = on
        for fn in self.subs:
            fn({"agent_changes.enabled"})


class Index:
    def __init__(self) -> None:
        self.listeners: list[Any] = []
        self.asked = 0

    def is_ignored(self, path: Path, _is_dir: bool) -> bool:
        self.asked += 1
        return "build" in path.parts


class Bridge:
    def __init__(self, connected: bool) -> None:
        self.connected = connected


class BridgeService:
    def __init__(self, connected: bool = True) -> None:
        self.open_diff_listeners: list[Any] = []
        self.client_listeners: list[Any] = []
        self.bridge = Bridge(connected)
        self.on_hook: Any = None

    def bridge_of(self, _root: Any) -> Bridge:
        return self.bridge


class Terminals:
    def __init__(self) -> None:
        self.before_prompt: Any = None
        self.turn: list[Any] = []

    def on_turn_end(self, fn: Any) -> Any:
        self.turn.append(fn)
        turn = self.turn
        return type("D", (), {"dispose": lambda self: turn.remove(fn)})()


class Ext:
    def __init__(self, services: dict[str, Any]) -> None:
        self.services = services

    def has(self, name: str) -> bool:
        return name in self.services

    def get(self, name: str) -> Any:
        return self.services[name]


class App:
    def __init__(self, store: Store, enabled: bool = True) -> None:
        self.runtime, self.dispatcher = Runtime(), Dispatcher()
        self.agent_changes = store
        self.settings = Settings(enabled)
        self.index = Index()
        self.has_index = True
        self.index_listeners: list[Any] = []

    def index_of(self, _root: Any) -> Index | None:
        return self.index if self.has_index else None


class Frame:
    def __init__(self, app: App, services: dict[str, Any]) -> None:
        self.app, self.ext = app, Ext(services)


def _hooks(*, enabled: bool = True, connected: bool = True, cps: Any = None) -> Any:
    store = Store(cps)
    term, bridge = Terminals(), BridgeService(connected)
    app = App(store, enabled)
    changed: list[tuple[Path, bool]] = []
    frame: Any = Frame(app, {"terminal": term, "claude_bridge": bridge})
    h = AgentHooks(frame, lambda r, n: changed.append((r, n)))
    h.hook()
    return h, store, term, bridge, app, changed


def test_prompt_label_is_one_short_line() -> None:
    assert prompt_label("  fix\n the   parser ") == "fix the parser"
    long = prompt_label("x" * 200)
    assert len(long) == 60 and long.endswith("…")


def test_should_note_needs_all_three() -> None:
    assert should_note(enabled=True, connected=True, has_checkpoint=True)
    assert not should_note(enabled=False, connected=True, has_checkpoint=True)
    assert not should_note(enabled=True, connected=False, has_checkpoint=True)
    assert not should_note(enabled=True, connected=True, has_checkpoint=False)


def test_tree_note_paths_moves_dirs_ignored_and_rescan() -> None:
    a, b, c = ROOT / "a.py", ROOT / "b.py", ROOT / "build" / "out.o"
    events = [
        Changed(a, 1, 1),
        Changed(a, 2, 2),
        Created(ROOT / "pkg", 1, 0, is_dir=True),
        Moved(a, b, 1, 1),
        Created(c, 1, 1),
        Deleted(ROOT / "gone.txt"),
        Rescan(ROOT),
    ]
    paths, rescan = tree_note_paths(events, lambda p, _d: "build" in p.parts)
    assert paths == [a, b, ROOT / "gone.txt"]
    assert rescan


def test_turn_watch_needs_output_time_and_idle() -> None:
    w = TurnWatch(seq=5, at=100.0)
    assert not w.finished("idle", 5, 200.0)  # nothing printed since the submit
    assert not w.finished("idle", 9, 100.0 + MIN_TURN_S / 2)  # too early
    assert not w.finished("wait", 9, 200.0)  # still working
    assert not w.finished("blocked", 9, 200.0)  # a permission dialog
    assert w.finished("idle", 9, 200.0)
    assert w.finished("input", 9, 200.0)  # the user already typed the next prompt


def test_prompt_gate_takes_the_checkpoint_before_typing() -> None:
    h, store, term, _bridge, app, changed = _hooks()
    assert term.before_prompt == h.before_prompt
    typed: list[str] = []
    term.before_prompt("t1", ROOT, "explain\nthis code", lambda: typed.append("x"))
    assert store.calls == [("checkpoint", ROOT, "explain this code", "prompt")]
    assert typed == ["x"]
    assert app.dispatcher.timers[0].cancelled  # the timeout fallback is not needed
    assert changed == [(ROOT, True)]
    assert h.known  # the project has a checkpoint now
    assert app.index.listeners  # and its tree events are watched


def test_no_project_types_at_once() -> None:
    h, store, term, *_ = _hooks()
    typed: list[int] = []
    term.before_prompt("t1", None, "hi", lambda: typed.append(2))
    assert typed == [2] and store.calls == []
    h.close()
    assert term.before_prompt is None and term.turn == []


def test_disabled_attaches_nothing_and_follows_the_setting() -> None:
    h, store, term, bridge, app, _changed = _hooks(enabled=False)
    h.watch(ROOT)
    assert term.before_prompt is None and term.turn == []
    assert bridge.open_diff_listeners == [] and app.index.listeners == []
    app.settings.set_enabled(True)
    assert term.before_prompt == h.before_prompt and len(term.turn) == 1
    assert bridge.open_diff_listeners == [h.open_diff] and len(app.index.listeners) == 1
    app.settings.set_enabled(False)
    assert term.before_prompt is None and term.turn == []
    assert bridge.open_diff_listeners == [] and app.index.listeners == []
    assert store.calls == []


def test_open_diff_records_a_source_pre_image() -> None:
    h, store, _term, bridge, *_ = _hooks()
    assert bridge.open_diff_listeners == [h.open_diff]
    bridge.open_diff_listeners[0](ROOT, ROOT / "a.py", b"old", 1234)
    bridge.open_diff_listeners[0](ROOT, ROOT / "new.py", None, 1235)
    assert store.calls == [
        ("pre", ROOT, ROOT / "a.py", b"old", "source", 1234),
        ("pre", ROOT, ROOT / "new.py", None, "source", 1235),
    ]
    h.close()
    assert bridge.open_diff_listeners == []


def test_tree_events_become_notes_only_when_connected_with_a_checkpoint() -> None:
    h, store, _term, bridge, app, _changed = _hooks()
    h.new_checkpoint(ROOT, "manual")
    store.calls.clear()
    fire = app.index.listeners[0]
    fire(Changed(ROOT / "a.py", 1, 1))
    fire(Changed(ROOT / "build" / "x.o", 1, 1))
    assert store.calls == [("note", ROOT, (ROOT / "a.py",))]
    bridge.bridge.connected = False
    fire(Changed(ROOT / "b.py", 1, 1))
    assert len(store.calls) == 1
    h.close()
    assert app.index.listeners == []


def test_after_a_restart_the_first_burst_asks_for_checkpoints() -> None:
    cp = Checkpoint("cp-1-0123456789ab", 1, str(ROOT))
    h, store, _term, _bridge, app, _changed = _hooks(cps=[cp])
    h.watch(ROOT)
    app.index.listeners[0](Changed(ROOT / "a.py", 1, 1))
    assert store.calls == [("note", ROOT, (ROOT / "a.py",))]


def test_turn_end_takes_a_turn_end_checkpoint() -> None:
    _h, store, term, *_ = _hooks()
    term.turn[0]("t1", ROOT)
    assert store.calls == [("checkpoint", ROOT, "", "turn_end")]


def test_without_a_claude_session_tree_events_cost_nothing() -> None:
    h, store, _term, _bridge, app, changed = _hooks(connected=False)
    h.new_checkpoint(ROOT, "manual")
    store.calls.clear()
    changed.clear()
    for i in range(100):
        app.index.listeners[0](Changed(ROOT / f"f{i}.py", 1, 1))
    assert app.index.asked == 0 and store.calls == [] and changed == []
    app.index.listeners[0](Rescan(ROOT))
    assert changed == [(ROOT, False)]  # a rescan still refreshes the pane


def test_a_big_burst_is_filtered_off_the_gui_thread() -> None:
    from untitled3000.ui.agent_changes import hooks as mod

    h, store, _term, _bridge, app, _changed = _hooks()
    h.new_checkpoint(ROOT, "manual")
    store.calls.clear()
    events = [Changed(ROOT / f"f{i}.py", 1, 1) for i in range(mod.BIG_BURST + 1)]
    h._events[__import__("untitled3000.core.paths", fromlist=["x"]).path_key(ROOT)] = events
    h._drain(ROOT, app.index)
    assert store.calls[0][0] == "note" and len(store.calls[0][2]) == mod.BIG_BURST + 1


def test_the_index_created_after_the_workspace_is_watched() -> None:
    h, store, _term, _bridge, app, _changed = _hooks()
    app.has_index = False
    h.watch(ROOT)  # the workspace is shown before its index exists
    assert app.index.listeners == []
    app.has_index = True
    for fn in app.index_listeners:
        fn(ROOT, app.index)
    assert len(app.index.listeners) == 1
    h.known[__import__("untitled3000.core.paths", fromlist=["x"]).path_key(ROOT)] = True
    app.index.listeners[0](Changed(ROOT / "a.py", 1, 1))
    assert store.calls == [("note", ROOT, (ROOT / "a.py",))]


def test_a_connecting_claude_session_starts_the_watch() -> None:
    h, _store, _term, bridge, app, _changed = _hooks()
    assert app.index.listeners == []
    for fn in bridge.client_listeners:
        fn(ROOT)
    assert len(app.index.listeners) == 1
    h.close()
    assert bridge.client_listeners == [] and app.index_listeners == []


def test_open_diff_reads_only_files_the_store_would_keep() -> None:
    from untitled3000.ui.bridge.diff import pre_image_cap

    assert pre_image_cap(2048) == 2048 * 1024
    assert pre_image_cap("nonsense") == 2048 * 1024
    assert pre_image_cap(-5) == 0


# -- projects without tree events -------------------------------------------------------------
class UnwatchedIndex(Index):
    """A WSL / network project: the tree watch is set up but not native."""

    def __init__(self, watched: bool = False) -> None:
        super().__init__()
        self.watch_started = True
        self.tree_watched = watched
        self.rules = type("R", (), {"excludes": ("node_modules",)})()


def _scanning(monkeypatch: Any, result: Any) -> list[tuple[Any, ...]]:
    from untitled3000.services.agent_changes import scan as scan_mod

    calls: list[tuple[Any, ...]] = []

    async def fake(root: Any, since_ms: int, **kw: Any) -> Any:
        calls.append((root, since_ms, kw))
        return result

    monkeypatch.setattr(scan_mod, "modified_since", fake)
    return calls


PROMPT = Checkpoint("cp-7-0123456789ab", 7, str(ROOT), "", "prompt")


def test_turn_end_of_an_unwatched_project_notes_the_scan_first(monkeypatch: Any) -> None:
    from untitled3000.services.agent_changes.scan import ScanResult

    h, store, term, _bridge, app, changed = _hooks(cps=[PROMPT])
    app.index = UnwatchedIndex()
    calls = _scanning(monkeypatch, ScanResult((str(ROOT / "a.py"),), True, "wsl"))
    term.turn[0]("t1", ROOT)
    # the notes go to the prompt checkpoint: queued before the turn-end one is taken
    assert store.calls == [
        ("note", ROOT, (str(ROOT / "a.py"),)),
        ("checkpoint", ROOT, "", "turn_end"),
    ]
    root, since, kw = calls[0]
    assert root == ROOT and since == 7  # since the newest checkpoint
    assert kw["ignored"] == app.index.is_ignored and "node_modules" in kw["patterns"]
    assert store.noted_at == PROMPT.id  # the scan's checkpoint, not whatever is newest later
    assert changed[-1] == (ROOT, True) and not h.scan_cut


def test_a_cut_scan_is_remembered_until_a_complete_one(monkeypatch: Any) -> None:
    from untitled3000.services.agent_changes.scan import ScanResult
    from untitled3000.ui.agent_changes.work import ScanOutcome

    h, _store, term, _bridge, app, _changed = _hooks(cps=[PROMPT])
    app.index = UnwatchedIndex()
    _scanning(monkeypatch, ScanResult((), False, "walk", "bound reached"))
    term.turn[0]("t1", ROOT)
    assert h.scan_cut == {PROMPT.id}
    h.scanned(ScanOutcome(PROMPT.id, True))
    assert not h.scan_cut


def test_a_watched_or_unconnected_project_is_not_scanned(monkeypatch: Any) -> None:
    from untitled3000.services.agent_changes.scan import ScanResult

    calls = _scanning(monkeypatch, ScanResult((str(ROOT / "a.py"),)))
    h, store, term, bridge, app, _changed = _hooks(cps=[PROMPT])
    app.index = UnwatchedIndex(watched=True)  # a native watch: its events are the source
    assert h.unwatched_scan(ROOT) is None
    term.turn[0]("t1", ROOT)
    assert store.calls == [("checkpoint", ROOT, "", "turn_end")]
    unwatched = UnwatchedIndex()
    app.index = unwatched
    bridge.bridge.connected = False  # nothing would be noted
    assert h.unwatched_scan(ROOT) is None
    unwatched.watch_started = False  # the watch is still being set up
    bridge.bridge.connected = True
    assert h.unwatched_scan(ROOT) is None
    unwatched.watch_started = True
    assert h.unwatched_scan(ROOT) is not None
    app.settings.set_enabled(False)
    assert h.unwatched_scan(ROOT) is None
    assert calls == []


# -- Claude Code hooks (a prompt typed straight into Claude Code, the Stop hook) -------------
def _hook(kind: str, prompt: str = "") -> Any:
    from untitled3000.core.claude_hooks import HookEvent

    return HookEvent(kind, session_id="s1", prompt=prompt)  # type: ignore[arg-type]


class Done:
    def __init__(self) -> None:
        self.n = 0

    def __call__(self) -> None:
        self.n += 1


def test_a_prompt_typed_in_claude_code_takes_a_prompt_checkpoint_before_the_answer() -> None:
    h, store, _term, bridge, _app, changed = _hooks()
    assert bridge.on_hook == h.hook_event
    done = Done()
    bridge.on_hook("t1", ROOT, _hook("prompt", "refactor\n the  parser"), done)
    assert store.calls == [("checkpoint", ROOT, "refactor the parser", "prompt")]
    assert done.n == 1 and changed == [(ROOT, True)]


def test_the_editors_prompt_makes_exactly_one_prompt_checkpoint() -> None:
    h, store, term, bridge, _app, _changed = _hooks()
    now = [100.0]
    h.clock = lambda: now[0]
    term.before_prompt("t1", ROOT, "explain this", lambda: None)
    now[0] += 3  # typed; Claude Code fires UserPromptSubmit for it
    done = Done()
    bridge.on_hook("t1", ROOT, _hook("prompt", "explain this"), done)
    assert done.n == 1
    assert [c[3] for c in store.calls] == ["prompt"]  # only the gate's
    # the next prompt typed in Claude Code is a new one
    bridge.on_hook("t1", ROOT, _hook("prompt", "and now this"), done)
    assert [c[3] for c in store.calls] == ["prompt", "prompt"] and done.n == 2
    # a gate mark of another terminal or an old one does not swallow a prompt
    term.before_prompt("t2", ROOT, "x", lambda: None)
    bridge.on_hook("t1", ROOT, _hook("prompt", "third"), done)
    assert len(store.calls) == 4  # the t2 gate + t1's third prompt
    now[0] += 1000
    bridge.on_hook("t2", ROOT, _hook("prompt", "much later"), done)
    assert len(store.calls) == 5 and done.n == 4


def test_stop_ends_the_turn_and_silences_the_heuristic_until_disconnect() -> None:
    _h, store, term, bridge, _app, _changed = _hooks()
    term.turn[0]("t1", ROOT)  # no hook seen yet: the heuristic counts
    assert [c[3] for c in store.calls] == ["turn_end"]
    done = Done()
    bridge.on_hook("t1", ROOT, _hook("prompt", "go"), done)
    term.turn[0]("t1", ROOT)  # the heuristic guessed an end while Claude still works
    assert [c[3] for c in store.calls] == ["turn_end", "prompt"]
    bridge.on_hook("t1", ROOT, _hook("stop"), done)
    assert [c[3] for c in store.calls] == ["turn_end", "prompt", "turn_end"] and done.n == 2
    term.turn[0]("t2", ROOT)  # another terminal without hooks: the heuristic still works
    assert len(store.calls) == 4
    # the session left: the next claude in that terminal may come without hooks
    bridge.bridge.connected = False
    for fn in bridge.client_listeners:
        fn(ROOT)
    term.turn[0]("t1", ROOT)
    assert len(store.calls) == 5


def test_a_still_connected_terminal_keeps_its_hook_state() -> None:
    _h, store, term, bridge, _app, _changed = _hooks()
    ep = type("E", (), {"targets": {"t1"}})()
    bridge.bridge.endpoints = {"local/t1": ep}  # type: ignore[attr-defined]
    client = type("C", (), {"endpoint": "local/t1"})()
    bridge.bridge.clients = lambda: [client]  # type: ignore[attr-defined]
    bridge.on_hook("t1", ROOT, _hook("prompt", "go"), Done())
    bridge.on_hook("t9", ROOT, _hook("prompt", "go"), Done())  # its session is gone
    for fn in bridge.client_listeners:
        fn(ROOT)
    n = len(store.calls)
    term.turn[0]("t1", ROOT)
    term.turn[0]("t9", ROOT)
    assert [c[3] for c in store.calls[n:]] == ["turn_end"]  # only t9's heuristic counts


def test_hooks_off_answer_at_once_and_change_nothing() -> None:
    h, store, term, bridge, app, _changed = _hooks()
    app.settings.values["agent_changes.cli_hooks"] = False
    done = Done()
    bridge.on_hook("t1", ROOT, _hook("prompt", "x"), done)
    bridge.on_hook("t1", ROOT, _hook("stop"), done)
    assert done.n == 2 and store.calls == []
    term.turn[0]("t1", ROOT)  # no hook state: the heuristic still works
    assert [c[3] for c in store.calls] == ["turn_end"]
    hook = h.hook_event
    app.settings.set_enabled(False)
    assert bridge.on_hook is None
    hook("t1", ROOT, _hook("prompt", "x"), done)
    assert done.n == 3 and len(store.calls) == 1


def test_a_failed_checkpoint_still_answers_the_hook() -> None:
    _h, store, _term, bridge, _app, _changed = _hooks()

    async def broken(*_a: Any, **_k: Any) -> Any:
        raise OSError("disk full")

    store.new_checkpoint = broken  # type: ignore[method-assign]
    done = Done()
    bridge.on_hook("t1", ROOT, _hook("prompt", "x"), done)
    assert done.n == 1


def test_a_prompt_in_an_unwatched_project_is_scanned_first(monkeypatch: Any) -> None:
    from untitled3000.services.agent_changes.scan import ScanResult

    _h, store, _term, bridge, app, _changed = _hooks(cps=[PROMPT])
    app.index = UnwatchedIndex()
    _scanning(monkeypatch, ScanResult((str(ROOT / "a.py"),), True, "wsl"))
    done = Done()
    bridge.on_hook("t1", ROOT, _hook("prompt", "next"), done)
    assert store.calls == [
        ("note", ROOT, (str(ROOT / "a.py"),)),
        ("checkpoint", ROOT, "next", "prompt"),
    ]
    assert done.n == 1
