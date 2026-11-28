"""Claude actions in the window (ui/bridge/actions/): the Claude submenu of the editor's
right-click menu, presets, the prompt box, sending through the terminal's PromptSink and
the bridge's at-mention — against fakes of the terminal, the target registry and the
bridge (the real ones are found through ``frame.ext`` the same way)."""

from __future__ import annotations

import concurrent.futures
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
import wx

from tests.ui.conftest import pump, wait_project
from untitled3000.core.claude_target import ClaudeTarget, SendResult, TargetRegistry, make_target
from untitled3000.core.commands import CommandInfo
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
    """The terminal service: a recording PromptSink + reveal."""

    result: SendResult = field(default_factory=lambda: SendResult("sent"))
    calls: list[tuple[str, str, bool]] = field(default_factory=list)
    revealed: list[tuple[str, bool]] = field(default_factory=list)

    def send_when_idle(self, target: ClaudeTarget, text: str, *, queue: bool = True) -> SendResult:
        self.calls.append((target.terminal_id, text, queue))
        return self.result

    def reveal(self, terminal_id: str, *, focus: bool = False) -> None:
        self.revealed.append((terminal_id, focus))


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
    assert env.terminal.calls == [
        (
            "t1",
            "Explain what the method `Shape.area` in shapes/geometry.py (lines 4-5) does and "
            "how it works.",
            True,
        )
    ]
    assert env.bridge.calls == [("t1", env.path, 3, 4)]  # 0-based, inclusive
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
    assert env.terminal.calls[0][1] == "function|report|12|total|python|shapes/geometry.py|{x}"
    assert env.bridge.calls == [("t1", env.path, 11, 11)]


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
    assert env.bridge.calls == [("t1", env.path, 9, 11)]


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
    assert env.terminal.calls[0][1].startswith("Where is the method `Shape.area`")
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
    env.terminal.result = SendResult("queued")
    env.run("claude.run_preset", name="Refactor")
    assert pump(lambda: len(env.terminal.calls) == 2)
    assert env.status.startswith("Queued for Claude Code in terminal t1")
    assert env.terminal.revealed == [("t1", True)]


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
    assert env.frame._status_action is None  # no terminal.new_claude in this build
    started: list[str] = []
    reg = env.frame.app.registry
    reg.register(CommandInfo("terminal.new_claude", lambda ctx: started.append("claude"), "T"))
    env.run("claude.run_preset", name="Explain this")
    assert "click here to start it" in env.status
    action: Any = env.frame._status_action
    action[1]()  # a click on the status message
    assert started == ["claude"]
    assert env.terminal.calls == []
    targets = env.targets
    targets.add(env.target)
    assert env.frame.context_keys()["claude_available"] is True


def test_target_gone_meanwhile_and_several_targets(env: Env) -> None:
    _caret(env.view, 4, 10)
    second = make_target(env.root, "t2")
    env.targets.add(second)
    env.run("claude.run_preset", name="Explain this")
    panel = env.frame.palette
    assert panel is not None and panel.IsShown()
    assert [it.payload.terminal_id for it in panel.items] == ["t2", "t1"]  # newest first
    panel._accept()
    assert pump(lambda: bool(env.terminal.calls))
    assert env.terminal.calls[-1][0] == "t2"
    env.run("claude.run_preset", name="Explain this")  # the one used last, no question
    assert pump(lambda: len(env.terminal.calls) == 2)
    assert env.terminal.calls[-1][0] == "t2" and not panel.IsShown()
    # the prompt box was opened for t2, which ends before Enter
    env.run("claude.ask")
    bar = env.frame.ext.get("claude_actions").bar
    assert pump(bar.IsShown)
    env.targets.remove("t2")
    bar.input.ChangeValue("why?")
    bar._on_key(_key(wx.WXK_RETURN))
    assert len(env.terminal.calls) == 2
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
    assert env.terminal.calls == [("t1", prefill.strip() + " why a float?", True)]
    assert env.bridge.calls == [("t1", env.path, 3, 4)]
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
