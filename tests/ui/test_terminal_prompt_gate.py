"""The terminal manager's before-prompt gate without a window (fake frame, fake PTY,
``ManualDispatcher``): a prompt is typed once, only after its gate, never twice and never
lost — also with a raising gate, a late answer, a queued second prompt or a terminal that
ends while the gate is open."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from tests.services.terminal.test_terminal_prompt import IDLE_SCREEN, IDLE_SOLID, report
from untitled3000.core.async_bridge import ManualDispatcher
from untitled3000.core.claude_target import TargetRegistry
from untitled3000.core.terminal_profiles import Profile
from untitled3000.services.terminal.prompt import IdleTracker
from untitled3000.ui.terminal.manager import Terminal, TerminalManager

ROOT = Path("/proj")


class Settings:
    def get(self, key: str, default: Any = None) -> Any:
        return {"terminal.claude.submit_delay_ms": 0}.get(key, default)

    def subscribe(self, _fn: Any) -> Any:
        return type("S", (), {"dispose": lambda self: None})()


class Ext:
    def __init__(self) -> None:
        self.s: dict[str, Any] = {}

    def has(self, name: str) -> bool:
        return name in self.s

    def get(self, name: str) -> Any:
        return self.s[name]

    def provide(self, name: str, obj: Any) -> None:
        self.s[name] = obj


class App:
    def __init__(self) -> None:
        self.dispatcher = ManualDispatcher()
        self.settings = Settings()


class Frame:
    def __init__(self) -> None:
        self.app = App()
        self.ext = Ext()
        self.ext.provide("claude_targets", TargetRegistry())


class Proc:
    def __init__(self) -> None:
        self.written: list[str] = []
        self.alive = True

    def write(self, data: str) -> None:
        self.written.append(data)


def _manager() -> tuple[TerminalManager, Terminal, Proc, ManualDispatcher]:
    frame: Any = Frame()
    m = TerminalManager(frame, None)  # type: ignore[arg-type]
    m.clock = lambda: frame.app.dispatcher.now
    proc = Proc()
    profile = Profile(id="claude", name="Claude", kind="claude", command=("claude",))
    t = Terminal("t1", ROOT, ROOT, profile=profile, state="running")
    t.process = proc  # type: ignore[assignment]
    t.idle = IdleTracker()
    m.terminals[t.id] = t
    return m, t, proc, frame.app.dispatcher


def _typed(proc: Proc) -> list[str]:
    return [w for w in proc.written if w != "\r"]


def _idle(t: Terminal, d: ManualDispatcher) -> None:
    """Claude Code is back at its empty prompt."""
    assert t.idle is not None
    d.advance(5)
    t.idle.output(d.now)
    t.idle.screen(report(IDLE_SCREEN, IDLE_SOLID, seen=t.idle.output_seq))
    d.advance(5)


def test_without_a_gate_the_prompt_is_typed_at_once() -> None:
    m, t, proc, d = _manager()
    m._type(t, "hello")
    d.run_pending()
    assert any("hello" in w for w in proc.written)


def test_the_gate_holds_the_prompt_and_proceed_works_once() -> None:
    m, t, proc, d = _manager()
    gates: list[Any] = []
    m.before_prompt = lambda tid, root, text, proceed: gates.append(proceed)
    m._type(t, "p1")
    d.run_pending()
    assert proc.written == [] and t.gating
    gates[0]()
    gates[0]()  # a second call (timer + answer) types nothing more
    d.advance(1)
    assert len([w for w in _typed(proc) if "p1" in w]) == 1 and not t.gating


def test_a_late_proceed_of_an_old_gate_does_not_release_the_next_one() -> None:
    m, t, proc, d = _manager()
    gates: list[Any] = []
    m.before_prompt = lambda tid, root, text, proceed: gates.append(proceed)
    m._type(t, "p1")
    gates[0]()  # e.g. the 20 s fallback
    d.advance(1)
    _idle(t, d)
    m._type(t, "p2")
    assert t.gating
    gates[0]()  # the late checkpoint answer of p1
    d.advance(1)
    assert not any("p2" in w for w in proc.written) and t.gating
    gates[1]()
    d.advance(1)
    typed = _typed(proc)
    assert sum("p1" in w for w in typed) == 1 and sum("p2" in w for w in typed) == 1


def test_a_raising_gate_types_the_prompt_once() -> None:
    m, t, proc, d = _manager()
    seen: list[Any] = []

    def gate(tid: str, root: Any, text: str, proceed: Any) -> None:
        seen.append(proceed)
        raise RuntimeError("boom")

    m.before_prompt = gate
    m._type(t, "p1")
    seen[0]()  # its timer firing later
    d.advance(1)
    assert sum("p1" in w for w in _typed(proc)) == 1 and not t.gating


def test_a_prompt_sent_during_the_gate_waits_and_follows() -> None:
    m, t, proc, d = _manager()
    gates: list[Any] = []
    m.before_prompt = lambda tid, root, text, proceed: gates.append(proceed)
    target: Any = type("T", (), {"terminal_id": "t1"})()
    _idle(t, d)
    assert m.send_when_idle(target, "p1").status == "sent"
    r = m.send_when_idle(target, "p2")
    assert r.status == "queued" and "checkpoint" in r.reason
    gates[0]()
    d.advance(1)
    assert sum("p1" in w for w in _typed(proc)) == 1
    _idle(t, d)  # the pump types p2 once Claude Code is idle again (its own gate first)
    assert len(gates) == 2
    gates[1]()
    d.advance(1)
    assert sum("p2" in w for w in _typed(proc)) == 1


def test_a_terminal_that_ends_during_the_gate_types_nothing() -> None:
    m, t, proc, d = _manager()
    gates: list[Any] = []
    m.before_prompt = lambda tid, root, text, proceed: gates.append(proceed)
    m._type(t, "p1")
    t.state = "exited"
    gates[0]()
    d.advance(1)
    assert proc.written == [] and not t.gating


def test_input_typed_during_the_gate_is_never_mixed_with_the_prompt() -> None:
    m, t, proc, d = _manager()
    events: list[Any] = []
    m.on_prompt_event(events.append)
    gates: list[Any] = []
    m.before_prompt = lambda tid, root, text, proceed: gates.append(proceed)
    m._type(t, "p1")
    d.advance(1)
    assert t.idle is not None
    t.idle.input(d.now)  # the user types into Claude Code's input box
    gates[0]()
    d.advance(1)
    assert proc.written == [] and not t.gating
    assert [e.kind for e in events] == ["failed"]


def test_append_still_types_after_input_during_the_gate() -> None:
    m, t, proc, d = _manager()
    gates: list[Any] = []
    m.before_prompt = lambda tid, root, text, proceed: gates.append(proceed)
    m._type(t, "p1", if_input="append")
    d.advance(1)
    assert t.idle is not None
    t.idle.input(d.now)
    gates[0]()
    d.advance(1)
    assert any("p1" in w for w in proc.written)
