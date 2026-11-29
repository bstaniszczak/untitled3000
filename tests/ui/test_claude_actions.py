"""Claude actions in the window (ui/bridge/actions/): the Claude submenu of the editor's
right-click menu, presets, the prompt box, sending through the terminal's PromptSink (one
prompt with the @-reference, submitted), a non-empty Claude Code input, waiting prompts in
the status bar, several Claude Code terminals (the active one) and the bridge's
at-mention — against fakes of the terminal, the target registry and the bridge (the real
ones are found through ``frame.ext`` the same way)."""

from __future__ import annotations

import concurrent.futures
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
import wx

from tests.ui.conftest import pump, wait_project
from untitled3000.core.claude_target import (
    ClaudeTarget,
    PromptEvent,
    SendResult,
    TargetRegistry,
    WaitingPrompt,
    make_target,
)
from untitled3000.core.paths import normalize_path
from untitled3000.core.settings import parse_settings_object
from untitled3000.core.symbols import Symbol, SymbolKind
from untitled3000.core.textpos import Pos, Span
from untitled3000.ui import editor_menu
from untitled3000.ui.bridge.actions.prompt_bar import PromptInput, input_owns_key
from untitled3000.ui.editor_menu import Entry

SRC = '''class Shape:
    """A shape."""

    def area(self) -> float:
        return 0.0

    def name(self) -> str:
        return "shape"


def report(shapes: list[Shape]) -> str:
    total = sum(s.area() for s in shapes)
    return f"{total}"
'''


# -- fakes ------------------------------------------------------------------------------------
@dataclass
class FakeTerminal:
    """The terminal service: a recording PromptSink (``results`` are answered first, then
    ``result``) + reveal + the waiting-prompt API."""

    result: SendResult = field(default_factory=lambda: SendResult("sent"))
    results: list[SendResult] = field(default_factory=list)
    calls: list[tuple[str, str, bool, str]] = field(default_factory=list)
    revealed: list[tuple[str, bool]] = field(default_factory=list)
    waiting: list[WaitingPrompt] = field(default_factory=list)
    listeners: list[Any] = field(default_factory=list)

    def send_when_idle(
        self, target: ClaudeTarget, text: str, *, queue: bool = True, if_input: str = "refuse"
    ) -> SendResult:
        self.calls.append((target.terminal_id, text, queue, if_input))
        return self.results.pop(0) if self.results else self.result

    def reveal(self, terminal_id: str, *, focus: bool = False) -> None:
        self.revealed.append((terminal_id, focus))

    def waiting_prompts(self) -> list[WaitingPrompt]:
        return list(self.waiting)

    def cancel_waiting(self, terminal_id: str | None = None) -> int:
        n = len(self.waiting)
        self.waiting.clear()
        return n

    def on_prompt_event(self, listener: Any) -> Any:
        self.listeners.append(listener)
        from untitled3000.core.disposable import Disposable

        return Disposable(lambda: self.listeners.remove(listener))


@dataclass
class FakeBridge:
    calls: list[tuple[str, Path, int, int]] = field(default_factory=list)

    def at_mention(self, target: ClaudeTarget, path: Path, line_start: int, line_end: int) -> None:
        self.calls.append((target.terminal_id, path, line_start, line_end))


@dataclass
class Env:
    frame: Any
    view: Any
    path: Path
    root: Path
    targets: TargetRegistry
    target: ClaudeTarget
    terminal: FakeTerminal
    bridge: FakeBridge

    @property
    def status(self) -> str:
        return self.frame.status.GetStatusText(0)

    def run(self, command: str, **args: Any) -> None:
        assert self.frame.run_command(command, args)


def _open(frame: Any, path: Path) -> Any:
    frame.open_file(path)
    assert pump(lambda: frame.find_view(normalize_path(path)) is not None)
    return frame.find_view(normalize_path(path))


def replace_service(frame: Any, name: str, service: Any) -> None:
    """Provide a fake in place of a real subsystem's service (the bridge subsystem provides
    ``claude_targets`` and ``claude_bridge`` itself)."""
    frame.ext._services.pop(name, None)
    frame.ext.provide(name, service)


@pytest.fixture
def env(u3k: Any, tmp_path: Path) -> Env:
    root = tmp_path / "proj"
    (root / "shapes").mkdir(parents=True)
    path = root / "shapes" / "geometry.py"
    path.write_text(SRC, encoding="utf-8")
    u3k.open_folder(root)
    wait_project(u3k)
    view = _open(u3k, path)
    targets = TargetRegistry()
    target = make_target(root, "t1")
    targets.add(target)
    terminal, bridge = FakeTerminal(), FakeBridge()
    replace_service(u3k, "claude_targets", targets)
    replace_service(u3k, "terminal", terminal)
    replace_service(u3k, "claude_bridge", bridge)
    actions = u3k.ext.get("claude_actions")
    actions._hooked_registry = actions._hooked_terminal = False
    actions.hook()  # follow the fakes
    return Env(u3k, view, normalize_path(path), root, targets, target, terminal, bridge)


def _caret(view: Any, line: int, col: int = 0) -> None:
    view.GotoPos(view.PositionFromLine(line) + col)


def _key(code: int, **mods: bool) -> wx.KeyEvent:
    evt = wx.KeyEvent(wx.wxEVT_KEY_DOWN)
    evt.SetKeyCode(code)
    evt.SetShiftDown(mods.get("shift", False))
    evt.SetControlDown(mods.get("ctrl", False))
    return evt


def _presets(frame: Any, presets: list[dict[str, str]]) -> None:
    frame.app.settings.set_layer(
        "user", parse_settings_object({"claude": {"prompt_presets": presets}})
    )


# -- the editor menu ----------------------------------------------------------------------------
def test_claude_submenu_with_the_presets_from_settings(env: Env) -> None:
    items = editor_menu.entries(env.frame, env.view)
    sub = items[-1]
    assert sub is not None and sub.children is not None and sub.label == "Claude"
    assert items[-2] is None  # its own group
    labels = [
        (e.label, dict(e.args)) for e in sub.children if e and e.command == "claude.run_preset"
    ]
    assert labels == [
        (n, {"name": n})
        for n in ("Explain this", "Where is it used", "Write tests", "Refactor", "Document")
    ]
    assert [e.command if e else None for e in sub.children][-3:] == [
        None,
        "claude.ask",
        "claude.mention_selection",
    ]
    _presets(env.frame, [{"name": "Review", "template": "Review {target}"}])
    sub = editor_menu.entries(env.frame, env.view)[-1]
    assert sub is not None and sub.children is not None
    assert sub.children[0] == Entry("claude.run_preset", args={"name": "Review"}, label="Review")
    # the real wx menu: a "Claude" submenu with the preset, Ask Claude…, Mention…
    menu = wx.Menu()
    editor_menu._fill(env.frame, menu, [sub], env.frame.command_context("context_menu"))
    item = menu.FindItemByPosition(0)
    assert item.GetItemLabelText() == "Claude" and item.GetSubMenu() is not None
    texts = [i.GetItemLabelText() for i in item.GetSubMenu().GetMenuItems()]
    assert texts[0] == "Review" and "Ask Claude…" in texts[-2]
    assert texts[-1] == "Mention Selection in Claude Code"
    menu.Destroy()


def test_no_claude_submenu_for_an_unsaved_buffer(env: Env) -> None:
    view = env.frame.new_file()
    assert all(e is None or e.children is None for e in editor_menu.entries(env.frame, view))


# -- scope → prompt + at-mention -----------------------------------------------------------------
def test_preset_on_the_method_at_the_caret(env: Env) -> None:
    _caret(env.view, 4, 10)  # inside Shape.area (Python outline, no language server)
    env.run("claude.run_preset", name="explain this")
    assert pump(lambda: bool(env.terminal.calls))
    # one prompt: Claude Code's own @-reference, the text, Enter (no separate at-mention)
    assert env.terminal.calls == [
        (
            "t1",
            "@shapes/geometry.py#L4-5 Explain what the method `Shape.area` in "
            "shapes/geometry.py (lines 4-5) does and how it works.\n",
            True,
            "replace",  # text in Claude Code's input is replaced without asking
        )
    ]
    assert env.bridge.calls == []
    assert env.status == "Sent to Claude Code in terminal t1"
    assert env.terminal.revealed == [("t1", True)]


def test_preset_placeholders_with_a_selection(env: Env) -> None:
    _presets(
        env.frame,
        [{"name": "Echo", "template": "{kind}|{symbol}|{lines}|{selection}|{language}|{path}|{x}"}],
    )
    start = env.view.PositionFromLine(11) + 4
    env.view.SetSelection(start, start + 5)  # "total" in report()
    env.run("claude.run_preset", name="Echo")
    assert pump(lambda: bool(env.terminal.calls))
    assert env.terminal.calls[0][1] == (
        "@shapes/geometry.py#L12 function|report|12|total|python|shapes/geometry.py|{x}\n"
    )
    # claude.reference false: only the prompt text
    env.frame.app.settings.set_layer(
        "user",
        parse_settings_object(
            {"claude": {"reference": False, "prompt_presets": [{"name": "E", "template": "x"}]}}
        ),
    )
    env.run("claude.run_preset", name="E")
    assert pump(lambda: len(env.terminal.calls) == 2)
    assert env.terminal.calls[1][1] == "x\n"


def test_symbol_range_from_the_language_server(env: Env) -> None:
    fn = Symbol(
        "from_lsp",
        int(SymbolKind.FUNCTION),
        Span(Pos(9, 0), Pos(12, 0)),
        Span(Pos(9, 4), Pos(9, 10)),
    )
    env.frame.symbols.forget(env.view)
    env.frame.symbols.lsp = lambda view: _done([fn])
    _caret(env.view, 10, 2)
    env.run("claude.run_preset", name="Document")
    assert pump(lambda: bool(env.terminal.calls))
    assert "the function `from_lsp`" in env.terminal.calls[0][1]
    assert env.terminal.calls[0][1].startswith("@shapes/geometry.py#L10-12 ")


def _done(symbols: list[Symbol]) -> concurrent.futures.Future[list[Symbol] | None]:
    f: concurrent.futures.Future[list[Symbol] | None] = concurrent.futures.Future()
    f.set_result(symbols)
    return f


def test_preset_picker_without_a_name_and_unknown_names(env: Env) -> None:
    _caret(env.view, 4, 10)
    env.run("claude.run_preset")
    panel = env.frame.palette
    assert panel is not None and panel.IsShown()
    assert [it.text for it in panel.items][:2] == ["Explain this", "Where is it used"]
    panel._move(1)
    panel._accept()
    assert pump(lambda: bool(env.terminal.calls))
    assert env.terminal.calls[0][1].startswith(
        "@shapes/geometry.py#L4-5 Where is the method `Shape.area`"
    )
    env.run("claude.run_preset", name="Nope")
    assert "No prompt preset 'Nope'" in env.status and "Explain this" in env.status


# -- results -------------------------------------------------------------------------------------
def test_refused_and_queued_results(env: Env) -> None:
    _caret(env.view, 4, 10)
    env.terminal.result = SendResult("refused", "Claude Code is not at its prompt")
    env.run("claude.run_preset", name="Refactor")
    assert pump(lambda: bool(env.terminal.calls))
    assert "Not sent to Claude Code in terminal t1: Claude Code is not at its prompt" in env.status
    assert env.terminal.revealed == []
    env.terminal.result = SendResult("queued", "Claude Code is working")
    env.run("claude.run_preset", name="Refactor")
    assert pump(lambda: len(env.terminal.calls) == 2)
    assert env.status.startswith("Waiting for Claude Code in terminal t1: it is busy")
    assert env.terminal.revealed == [("t1", True)]


def test_auto_submit_off_only_pastes(env: Env) -> None:
    _caret(env.view, 4, 10)
    env.frame.app.settings.set_layer(
        "user", parse_settings_object({"claude": {"auto_submit": False}})
    )
    env.run("claude.run_preset", name="Explain this")
    assert pump(lambda: bool(env.terminal.calls))
    text = env.terminal.calls[0][1]
    assert text.startswith("@shapes/geometry.py#L4-5 Explain") and not text.endswith("\n")
    assert env.status.startswith("Pasted into Claude Code in terminal t1 — edit it there")


# -- a non-empty Claude Code input -----------------------------------------------------------
def test_non_empty_input_is_replaced_without_asking(env: Env) -> None:
    _caret(env.view, 4, 10)
    env.run("claude.run_preset", name="Explain this")
    assert pump(lambda: bool(env.terminal.calls))
    assert env.terminal.calls[0][3] == "replace"
    panel = env.frame.palette
    assert panel is None or not panel.IsShown()
    assert env.status == "Sent to Claude Code in terminal t1"
    # the terminal could not clear the input after all: said so, nothing typed
    for fn in env.terminal.listeners:
        fn(PromptEvent("failed", "t1", "Claude Code's input could not be cleared"))
    want = "Not sent to Claude Code in terminal t1: Claude Code's input could not be cleared"
    assert want in env.status


def test_non_empty_input_asks_replace_append_or_cancel(env: Env) -> None:
    _caret(env.view, 4, 10)
    env.frame.app.settings.set_layer(
        "user", parse_settings_object({"claude": {"confirm_replace_input": True}})
    )
    env.terminal.results = [SendResult("input", "Claude Code's input is not empty", "fix it")]
    env.run("claude.run_preset", name="Explain this")
    assert pump(lambda: bool(env.terminal.calls))
    panel = env.frame.palette
    assert panel is not None and panel.IsShown()
    assert [it.text for it in panel.items] == ["Replace it", "Append to it", "Cancel"]
    assert env.terminal.revealed == []  # nothing typed yet
    panel._accept()  # Replace
    assert pump(lambda: len(env.terminal.calls) == 2)
    first, second = env.terminal.calls
    assert first[3] == "refuse" and second[3] == "replace" and second[1] == first[1]
    assert env.status == "Sent to Claude Code in terminal t1"
    # Cancel: nothing more is sent
    env.terminal.results = [SendResult("input", "x", "draft")]
    env.run("claude.run_preset", name="Explain this")
    assert pump(lambda: len(env.terminal.calls) == 3)
    panel = env.frame.palette
    assert panel is not None and panel.IsShown()
    panel._move(2)
    panel._accept()
    assert pump(lambda: "input was left as it is" in env.status)
    assert len(env.terminal.calls) == 3
    # it changed again meanwhile: refused, never asked twice
    env.terminal.results = [SendResult("input", "x", "a"), SendResult("input", "x", "b")]
    env.run("claude.run_preset", name="Explain this")
    assert pump(lambda: len(env.terminal.calls) == 4)
    panel = env.frame.palette
    assert panel is not None
    panel._move(1)
    panel._accept()  # Append
    assert pump(lambda: len(env.terminal.calls) == 5)
    assert env.terminal.calls[-1][3] == "append"
    assert pump(lambda: "Not sent" in env.status and "not empty" in env.status)


# -- waiting prompts in the status bar ---------------------------------------------------------
def test_waiting_prompt_in_the_status_bar_and_cancel(env: Env) -> None:
    actions = env.frame.ext.get("claude_actions")
    field_text = lambda: env.frame.ext.status._texts.get("claude_prompt", "")  # noqa: E731
    assert field_text() == ""
    env.terminal.waiting = [WaitingPrompt("t1", "x", 1.0, 2.0)]
    for fn in env.terminal.listeners:
        fn(PromptEvent("queued", "t1", "Claude Code is working"))
    assert field_text() == "1 prompt waiting for Claude Code — click to cancel"
    actions.status_clicked()  # a click on the field cancels it
    assert env.terminal.waiting == [] and field_text() == ""
    assert env.status == "Cancelled the prompt waiting for Claude Code"
    for fn in env.terminal.listeners:
        fn(PromptEvent("expired", "t1", "Claude Code stayed busy too long"))
    assert "expired" in env.status
    for fn in env.terminal.listeners:
        fn(PromptEvent("sent", "t1"))
    assert env.status == "Sent the waiting prompt to Claude Code in terminal t1"
    env.run("claude.cancel_waiting_prompt")
    assert env.status == "No prompt is waiting for Claude Code"


def test_no_terminal_sink_and_no_bridge(u3k: Any, tmp_path: Path) -> None:
    """Only a target registry: the prompt is refused (no PromptSink), nothing is mentioned."""
    root = tmp_path / "p"
    root.mkdir()
    (root / "a.py").write_text("def f():\n    pass\n", encoding="utf-8")
    u3k.open_folder(root)
    wait_project(u3k)
    view = _open(u3k, root / "a.py")
    targets = TargetRegistry()
    targets.add(make_target(root, "x"))
    replace_service(u3k, "claude_targets", targets)
    u3k.ext._services.pop("terminal", None)  # no terminal subsystem → no PromptSink
    u3k.ext._services.pop("claude_bridge", None)
    view.GotoPos(view.PositionFromLine(1))
    assert u3k.run_command("claude.run_preset", {"name": "Explain this"})
    assert pump(lambda: "Not sent" in u3k.status.GetStatusText(0))
    assert "cannot send prompts" in u3k.status.GetStatusText(0)
    assert u3k.run_command("claude.mention_selection")
    assert "no IDE bridge" in u3k.status.GetStatusText(0)


def test_no_target_says_how_to_start_claude_code(env: Env) -> None:
    env.targets.remove("t1")
    assert env.frame.context_keys()["claude_available"] is False
    env.run("claude.ask")
    assert not env.frame.ext.get("claude_actions").bar.IsShown()
    assert env.status.startswith("Start Claude Code in the terminal first")
    assert "click here to start it" in env.status  # the terminal provides terminal.new_claude
    started: list[str] = []
    env.frame.run_command = lambda name, *a, **k: started.append(name) or True  # type: ignore[method-assign]
    action: Any = env.frame._status_action
    action[1]()  # a click on the status message
    assert started == ["terminal.new_claude"]
    assert env.terminal.calls == []
    targets = env.targets
    targets.add(env.target)
    assert env.frame.context_keys()["claude_available"] is True


def test_target_gone_meanwhile_and_several_targets(env: Env) -> None:
    _caret(env.view, 4, 10)
    field_text = lambda: env.frame.ext.status._texts.get("claude_prompt", "")  # noqa: E731
    second = make_target(env.root, "t2")
    env.targets.add(second)
    assert field_text() == "→ Claude Code in t2"  # the newest until one is chosen
    env.run("claude.run_preset", name="Explain this")
    panel = env.frame.palette
    assert panel is not None and panel.IsShown()
    assert [it.payload.terminal_id for it in panel.items] == ["t2", "t1"]  # active first
    panel._move(1)
    panel._accept()
    assert pump(lambda: bool(env.terminal.calls))
    assert env.terminal.calls[-1][0] == "t1"
    assert env.targets.active_for(env.root) is env.target
    assert field_text() == "→ Claude Code in t1"
    env.run("claude.run_preset", name="Explain this")  # the active one, no question
    assert pump(lambda: len(env.terminal.calls) == 2)
    assert env.terminal.calls[-1][0] == "t1" and not panel.IsShown()
    env.targets.set_active("t2")  # its terminal was focused
    assert field_text() == "→ Claude Code in t2"
    env.run("claude.run_preset", name="Explain this")
    assert pump(lambda: len(env.terminal.calls) == 3)
    assert env.terminal.calls[-1][0] == "t2"
    # the prompt box was opened for t2, which ends before Enter
    env.run("claude.ask")
    bar = env.frame.ext.get("claude_actions").bar
    assert pump(bar.IsShown)
    env.targets.remove("t2")
    bar.input.ChangeValue("why?")
    bar._on_key(_key(wx.WXK_RETURN))
    assert len(env.terminal.calls) == 3
    assert bar.IsShown() and "no longer running" in bar.info.GetLabel()


# -- the prompt box -------------------------------------------------------------------------------
def test_prompt_box_enter_escape_history(env: Env) -> None:
    _caret(env.view, 4, 10)
    env.run("claude.ask")
    bar = env.frame.ext.get("claude_actions").bar
    assert pump(bar.IsShown)
    prefill = "About the method `Shape.area` in shapes/geometry.py (lines 4-5): "
    assert bar.input.GetValue() == prefill
    assert "shapes/geometry.py:4-5 → Claude Code in terminal t1" in bar.info.GetLabel()
    assert isinstance(bar.input, PromptInput)
    bar.input.ChangeValue(prefill + "why a float?")
    bar._on_key(_key(wx.WXK_RETURN))
    assert not bar.IsShown()
    assert env.terminal.calls == [
        ("t1", "@shapes/geometry.py#L4-5 " + prefill.strip() + " why a float?\n", True, "replace")
    ]
    assert env.bridge.calls == []
    # again: Up recalls the sent prompt, Down brings the draft back, Escape cancels
    env.run("claude.ask")
    assert pump(bar.IsShown)
    bar.input.ChangeValue("draft")
    bar._on_key(_key(wx.WXK_UP))
    assert bar.input.GetValue() == prefill + "why a float?"
    bar._on_key(_key(wx.WXK_DOWN))
    assert bar.input.GetValue() == "draft"
    bar._on_key(_key(wx.WXK_ESCAPE))
    assert not bar.IsShown() and len(env.terminal.calls) == 1
    # refused: the box stays open with the text and says why
    env.terminal.result = SendResult("refused", "busy")
    env.run("claude.ask", text="explain")
    assert pump(bar.IsShown)
    assert bar.input.GetValue() == "explain"
    bar.submit()
    assert bar.IsShown() and bar.input.GetValue() == "explain"
    assert "Not sent: busy" in bar.info.GetLabel()
    bar.close()


def test_prompt_input_keeps_its_keys() -> None:
    for key in ("a", "shift+a", "enter", "escape", "up", "down", "home", "ctrl+a", "ctrl+v"):
        assert input_owns_key(key), key
    for key in ("ctrl+shift+p", "ctrl+s", "f5", "shift+f3", "alt+1", "ctrl++"):
        assert not input_owns_key(key), key
    assert input_owns_key("+")


def test_mention_selection_only_mentions(env: Env) -> None:
    env.view.SetSelection(env.view.PositionFromLine(10), env.view.PositionFromLine(12))
    env.run("claude.mention_selection")
    assert pump(lambda: bool(env.bridge.calls))
    assert env.bridge.calls == [("t1", env.path, 10, 11)]
    assert env.terminal.calls == []
    assert env.status == "Mentioned shapes/geometry.py:11-12 in Claude Code in terminal t1"
    assert env.terminal.revealed == [("t1", True)]


def test_focus_terminal_setting(env: Env) -> None:
    env.frame.app.settings.set_layer(
        "user", parse_settings_object({"claude": {"focus_terminal": False}})
    )
    _caret(env.view, 4, 10)
    env.run("claude.run_preset", name="Explain this")
    assert pump(lambda: bool(env.terminal.revealed))
    assert env.terminal.revealed == [("t1", False)]
