"""The Claude actions of one window (``frame.ext.get("claude_actions")``).

From the editor to the running Claude Code: work out the code at the caret
(:func:`~untitled3000.ui.bridge.actions.model.make_scope` over the window's document
symbols — LSP ``documentSymbol``, else our own outline), compose the prompt (a preset or
the prompt box), then

1. ``claude_bridge.at_mention(target, path, line_start, line_end)`` — the file and range
   as context, when the IDE bridge is installed (0-based inclusive lines);
2. ``PromptSink.send_when_idle(target, text)`` — the terminal types the prompt into that
   Claude Code once it is idle at its prompt (or queues / refuses it);
3. the result in the status bar, the terminal brought to the front.

The other subsystems are found by name through ``frame.ext`` and may be missing (the UI
then says what to do): ``claude_targets`` (a ``TargetRegistry``), ``terminal`` (a
``PromptSink``; optional ``reveal(terminal_id, focus=…)``), ``claude_bridge``
(``at_mention``). Everything runs on the GUI thread; finding symbols may wait for the
language server (callback, never blocking).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

import wx

from untitled3000.core.claude_target import (
    ClaudeTarget,
    PromptSink,
    RefusingPromptSink,
    SendResult,
    TargetRegistry,
)
from untitled3000.core.textpos import Span
from untitled3000.ui.bridge.actions.model import (
    ActionScope,
    PromptHistory,
    PromptPreset,
    fill_template,
    find_preset,
    make_scope,
    parse_presets,
    pick_target,
    target_label,
)
from untitled3000.ui.bridge.actions.prompt_bar import PromptBar
from untitled3000.ui.editor_menu import Entry

if TYPE_CHECKING:
    from untitled3000.core.symbols import Symbol
    from untitled3000.ui.editor.view import EditorView
    from untitled3000.ui.main_frame import MainFrame

log = logging.getLogger(__name__)

# names of the services other subsystems provide (frame.ext.provide)
TARGETS_SERVICE = "claude_targets"
TERMINAL_SERVICE = "terminal"
BRIDGE_SERVICE = "claude_bridge"
NEW_CLAUDE_COMMAND = "terminal.new_claude"

NO_TARGET = "Start Claude Code in the terminal first"
DEFAULT_ASK = "About {target} in {path} (lines {lines}): "


class ClaudeActions:
    def __init__(self, frame: MainFrame) -> None:
        self.frame = frame
        self.history = PromptHistory()
        self.bar = PromptBar(frame.center, frame.app.theme, history=self.history)
        self.bar.Hide()
        sizer = frame.center.GetSizer()
        if sizer is not None:  # below the editor area and the find panel
            sizer.Add(self.bar, 0, wx.EXPAND)
        self.last_target_id: str | None = None

    # -- the other subsystems --------------------------------------------------------------
    def _service(self, name: str) -> Any:
        ext = self.frame.ext
        return ext.get(name) if ext.has(name) else None

    @property
    def registry(self) -> TargetRegistry | None:
        return self._service(TARGETS_SERVICE)

    @property
    def bridge(self) -> Any:
        return self._service(BRIDGE_SERVICE)

    def sink(self) -> PromptSink:
        term = self._service(TERMINAL_SERVICE)
        if term is not None and callable(getattr(term, "send_when_idle", None)):
            return term
        sink = getattr(term, "prompt_sink", None)
        if sink is not None:
            return sink
        return RefusingPromptSink("the terminal cannot send prompts to Claude Code")

    def targets(self) -> list[ClaudeTarget]:
        """The Claude Code processes of the current project, oldest first."""
        reg = self.registry
        return reg.for_project(self.frame.project_root) if reg is not None else []

    def available(self) -> bool:
        reg = self.registry
        return reg is not None and bool(reg.for_project(self.frame.project_root))

    # -- settings --------------------------------------------------------------------------
    def _setting(self, view: EditorView | None, key: str, default: Any) -> Any:
        if view is not None:
            return view.setting(key, default)
        return self.frame.app.settings.get(key, default)

    def presets(self, view: EditorView | None) -> list[PromptPreset]:
        return parse_presets(self._setting(view, "claude.prompt_presets", []))

    # -- scope -----------------------------------------------------------------------------
    def scope_of(self, view: EditorView, symbols: list[Symbol]) -> ActionScope:
        """The scope at the view's caret / main selection for these document symbols."""
        a, b = view.GetSelectionStart(), view.GetSelectionEnd()
        selection = Span(view.pos_of(a), view.pos_of(b)) if a != b else None

        def lines_text(first: int, last: int) -> str:
            start = view.PositionFromLine(first)
            end = view.GetLineEndPosition(last)
            return view.GetTextRange(start, end)

        return make_scope(
            path=view.buffer.path,
            project_root=self.frame.project_root,
            language=view.buffer.syntax,
            symbols=symbols,
            caret=view.pos_of(view.GetCurrentPos()),
            selection=selection,
            selected_text=view.GetSelectedText() if selection is not None else "",
            lines_text=lines_text,
        )

    def with_scope(self, view: EditorView, then: Callable[[ActionScope], None]) -> None:
        """``then(scope)`` once the document symbols are known (at once when cached)."""

        def got(v: EditorView, symbols: list[Symbol]) -> None:
            if v:  # not closed meanwhile
                then(self.scope_of(v, symbols))

        self.frame.symbols.request(view, got)

    # -- target ----------------------------------------------------------------------------
    def with_target(self, then: Callable[[ClaudeTarget], None]) -> None:
        """``then(target)`` with the project's Claude Code: the one used last, the only
        one, or the one picked from a list; without any, the hint how to start one."""
        targets = self.targets()
        if not targets:
            self.hint_no_target()
            return
        target = pick_target(targets, self.last_target_id)
        if target is not None:
            then(target)
            return
        from untitled3000.ui.palette import QuickItem

        items = [QuickItem(target_label(t), hint=str(t.cwd), payload=t) for t in reversed(targets)]

        def chosen(item: QuickItem) -> None:
            self.last_target_id = item.payload.terminal_id
            then(item.payload)

        self.frame.quick_panel().show(items, chosen, placeholder="Send to which Claude Code?")

    def hint_no_target(self) -> None:
        frame = self.frame
        if NEW_CLAUDE_COMMAND in frame.app.registry:
            frame.set_status_action(
                f"{NO_TARGET} — click here to start it",
                lambda: frame.run_command(NEW_CLAUDE_COMMAND, None, "menu"),
                timeout=15,
            )
        else:
            frame.set_status_message(f"{NO_TARGET} (Claude Code runs in the terminal)", 10)

    def _alive(self, target: ClaudeTarget) -> ClaudeTarget | None:
        reg = self.registry
        return reg.get(target.terminal_id) if reg is not None else None

    # -- actions ---------------------------------------------------------------------------
    def ask(self, view: EditorView, text: str | None = None) -> None:
        """Open the prompt box about the code at the caret (prefilled with ``text``, else
        ``claude.ask_template``)."""

        def with_target(target: ClaudeTarget) -> None:
            self.with_scope(view, lambda scope: self._open_bar(view, scope, target, text))

        self.with_target(with_target)

    def _open_bar(
        self, view: EditorView, scope: ActionScope, target: ClaudeTarget, text: str | None
    ) -> None:
        if text is None:
            template = str(self._setting(view, "claude.ask_template", DEFAULT_ASK))
            text = fill_template(template, scope)

        def submit(prompt: str) -> bool:
            result = self.send(scope, target, prompt, view=view)
            if result.status == "refused":
                self.bar.set_info(f"Not sent: {result.reason}", error=True)
                return False
            return True

        self.bar.open(f"{scope.summary} → {target_label(target)}", text, submit, return_focus=view)

    def run_preset(self, view: EditorView, name: str | None = None) -> None:
        """Send the preset ``name`` about the code at the caret (no name: pick one)."""
        presets = self.presets(view)
        if not presets:
            self.frame.show_error("No prompt presets (setting claude.prompt_presets)")
            return
        if name is None:
            from untitled3000.ui.palette import QuickItem

            items = [QuickItem(p.name, hint=p.template[:60], payload=p) for p in presets]
            self.frame.quick_panel().show(
                items, lambda it: self._run(view, it.payload), placeholder="Ask Claude Code to…"
            )
            return
        preset = find_preset(presets, name)
        if preset is None:
            known = ", ".join(p.name for p in presets)
            self.frame.show_error(f"No prompt preset {name!r} (claude.prompt_presets: {known})")
            return
        self._run(view, preset)

    def _run(self, view: EditorView, preset: PromptPreset) -> None:
        def with_target(target: ClaudeTarget) -> None:
            def go(scope: ActionScope) -> None:
                self.send(scope, target, fill_template(preset.template, scope), view=view)

            self.with_scope(view, go)

        if view:
            self.with_target(with_target)

    def mention(self, view: EditorView) -> None:
        """Only the at-mention: the selection (else the symbol / line at the caret) becomes
        context in Claude Code's prompt, nothing is typed."""
        if self.bridge is None:
            self.frame.show_error("Claude Code is not connected to the editor (no IDE bridge)")
            return

        def with_target(target: ClaudeTarget) -> None:
            def go(scope: ActionScope) -> None:
                if scope.path is None:
                    self.frame.show_error(
                        "Save the file first: Claude Code refers to files by path"
                    )
                elif self._mention(target, scope):
                    self.frame.set_status_message(
                        f"Mentioned {scope.display_path}:{scope.lines} in {target_label(target)}"
                    )
                    self.reveal(target, view=view)

            self.with_scope(view, go)

        self.with_target(with_target)

    # -- sending ---------------------------------------------------------------------------
    def _mention(self, target: ClaudeTarget, scope: ActionScope) -> bool:
        bridge = self.bridge
        if bridge is None or scope.path is None:
            return False
        try:
            status = bridge.at_mention(target, scope.path, scope.line_start, scope.line_end)
        except Exception as e:
            log.exception("at_mention failed")
            self.frame.show_error(f"Could not mention the code in Claude Code: {e}")
            return False
        if status == "no_bridge":  # the bridge service's MentionStatus ("sent" / "queued")
            self.frame.show_error("Claude Code is not connected to the editor (no IDE bridge)")
            return False
        return True

    def send(
        self, scope: ActionScope, target: ClaudeTarget, text: str, *, view: EditorView | None = None
    ) -> SendResult:
        """At-mention the scope (when the bridge is there), type ``text`` into the target's
        Claude Code, report the result in the status bar."""
        text = text.strip()
        live = self._alive(target)
        if live is None:
            result = SendResult("refused", "that Claude Code is no longer running")
        else:
            target = live
            self.last_target_id = target.terminal_id
            self._mention(target, scope)
            try:
                result = self.sink().send_when_idle(target, text, queue=True)
            except Exception as e:
                log.exception("send_when_idle failed")
                result = SendResult("refused", str(e) or type(e).__name__)
        label = target_label(target)
        if result.status == "sent":
            self.frame.set_status_message(f"Sent to {label}")
        elif result.status == "queued":
            self.frame.set_status_message(
                f"Queued for {label}: it is busy, the prompt is typed when it is idle", 8
            )
        else:
            self.frame.show_error(f"Not sent to {label}: {result.reason or 'refused'}")
        if result.status != "refused":
            self.reveal(target, view=view)
        return result

    def reveal(self, target: ClaudeTarget, *, view: EditorView | None = None) -> None:
        """Bring the target's terminal to the front (``claude.focus_terminal``: and give it
        the keyboard focus)."""
        term = self._service(TERMINAL_SERVICE)
        fn = getattr(term, "reveal", None)
        if not callable(fn):
            return
        focus = bool(self._setting(view, "claude.focus_terminal", True))
        try:
            fn(target.terminal_id, focus=focus)
        except Exception:
            log.exception("terminal.reveal failed")

    # -- the editor's right-click menu -----------------------------------------------------
    def menu_group(self, view: EditorView) -> list[Entry | None] | None:
        """The *Claude* submenu: the presets, Ask Claude…, Mention in Claude Code (for a
        file on disk — Claude Code refers to files by path)."""
        if view.buffer.path is None:
            return None
        children: list[Entry | None] = [
            Entry("claude.run_preset", args={"name": p.name}, label=p.name)
            for p in self.presets(view)
        ]
        children += [None, Entry("claude.ask"), Entry("claude.mention_selection")]
        return [Entry.submenu("Claude", children)]
