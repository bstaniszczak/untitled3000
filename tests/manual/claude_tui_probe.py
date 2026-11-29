"""Manual check: the idle heuristic and prompt typing against the real Claude Code TUI.

Not collected by pytest. Starts the real ``claude`` in a pseudo console (the terminal's own
``spawn_pty``) with an **empty temporary** ``CLAUDE_CONFIG_DIR`` — no credentials, the
``ANTHROPIC_*`` / ``CLAUDE*`` variables removed — so a submitted prompt can only end in
Claude Code's "Not logged in" answer; nothing reaches a model, your own configuration is
never read or changed. The screens are rendered with pyte (not a dependency of the
project; ``uv run --with pyte`` provides it for this run only):

    uv run --with pyte python tests/manual/claude_tui_probe.py [folder]

It prints, with what ``services/terminal/prompt.IdleTracker`` makes of each screen:

1. the onboarding theme picker (nothing seeded) and the folder-trust question (onboarding
   done) — both must be ``blocked`` (a menu's U+276F cursor is not the prompt);
2. the idle screen (onboarding done, folder trusted) — the input box between two rules,
   "Not logged in" in the status line (``blocked`` here; idle with a login);
3. the editor's paste (``paste_payload``, bracketed) of a one-line and a two-line prompt,
   then Enter as a separate keystroke — both must be submitted (the reference
   ``@README.md#L1`` is read: "Read README.md (1 line)"), never left as text in the input;
4. text in the input, then the clear keys (Escape, Escape) — the input must be empty.

Checked with 2.1.332 (2026-11-29): all four as described; Ctrl+L did not clear the input.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

import pyte  # noqa: E402  # pyright: ignore[reportMissingImports]

from untitled3000.services.terminal.prompt import (  # noqa: E402
    CLEAR_INPUT,
    CLEAR_KEY_DELAY,
    IdleTracker,
    ScreenReport,
    paste_payload,
)
from untitled3000.services.terminal.pty import spawn_pty  # noqa: E402

COLS, ROWS = 120, 40


class Claude:
    def __init__(self, folder: Path, seed: dict | None) -> None:
        self.cfg = Path(tempfile.mkdtemp(prefix="u3k-claude-probe-"))
        if seed is not None:
            (self.cfg / ".claude.json").write_text(json.dumps(seed), encoding="utf-8")
        env = {
            k: v
            for k, v in os.environ.items()
            if not k.upper().startswith(("CLAUDE", "ANTHROPIC", "VSCODE_"))
            and k.upper() not in ("TERM_PROGRAM", "TERM_PROGRAM_VERSION")
        }
        env.update(CLAUDE_CONFIG_DIR=str(self.cfg), TERM="xterm-256color", COLORTERM="truecolor")
        exe = shutil.which("claude") or str(
            Path.home() / ".local" / "bin" / ("claude.exe" if os.name == "nt" else "claude")
        )
        self.pty = spawn_pty([exe], env=env, cwd=str(folder), cols=COLS, rows=ROWS)
        self.screen = pyte.Screen(COLS, ROWS)
        self.stream = pyte.Stream(self.screen)
        self.lock = threading.Lock()
        self.last = time.monotonic()
        self.raw = ""
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        while True:
            data = self.pty.read()
            if data is None:
                return
            with self.lock:
                self.raw += data
                self.stream.feed(data)
                self.last = time.monotonic()

    def settle(self, quiet: float = 1.5, limit: float = 30.0) -> None:
        t0 = time.monotonic()
        while time.monotonic() - t0 < limit:
            time.sleep(0.2)
            with self.lock:
                if time.monotonic() - self.last > quiet:
                    return

    def lines(self) -> list[str]:
        with self.lock:
            return [
                "".join(self.screen.buffer[y][x].data for x in range(COLS)).rstrip()
                for y in range(ROWS)
            ]

    def show(self, title: str) -> None:
        ls = self.lines()
        print(f"===== {title}")
        for i, ln in enumerate(ls):
            if ln:
                print(f"{i:2d}|{ln}")
        t = IdleTracker()
        t.screen(ScreenReport(tuple(ls), tuple(ls), -1, 0))
        st = t.state(1e9)
        print(f"-> heuristic: {st.kind} {st.reason!r} draft={st.draft!r}")

    def type_prompt(self, text: str) -> None:
        data, submit = paste_payload(text, bracketed="\x1b[?2004h" in self.raw)
        self.pty.write(data)
        time.sleep(0.15)
        self.settle(0.3, 3)
        if submit:
            self.pty.write("\r")

    def close(self) -> None:
        self.pty.kill()
        time.sleep(0.5)
        self.pty.close()
        shutil.rmtree(self.cfg, ignore_errors=True)


def main() -> None:
    folder = Path(sys.argv[1] if len(sys.argv) > 1 else tempfile.mkdtemp()).resolve()
    readme = folder / "README.md"
    made = not readme.exists()
    if made:
        readme.write_text("probe\n", encoding="utf-8")
    trusted = {"projects": {folder.as_posix(): {"hasTrustDialogAccepted": True}}}
    try:
        for title, seed in (
            ("onboarding (theme picker)", None),
            ("folder trust question", {"hasCompletedOnboarding": True, "theme": "dark"}),
        ):
            c = Claude(folder, seed)
            try:
                c.settle(2.0)
                c.show(title)
            finally:
                c.close()
        c = Claude(folder, {"hasCompletedOnboarding": True, "theme": "dark", **trusted})
        try:
            c.settle(2.0)
            c.show("idle")
            c.type_prompt("@README.md#L1 hello\n")
            c.settle(2.0)
            c.show("one-line prompt + Enter (submitted: not in the input any more)")
            c.type_prompt("first line\nsecond line\n")
            c.settle(2.0)
            c.show("two-line prompt + Enter (submitted)")
            c.pty.write("\x1b[200~typed by hand\x1b[201~")
            c.settle(1.0)
            c.show("text typed by hand (input)")
            for key in CLEAR_INPUT:
                c.pty.write(key)
                time.sleep(CLEAR_KEY_DELAY)
            c.settle(1.0)
            c.show("after the clear keys (empty input)")
        finally:
            c.close()
    finally:
        if made:
            readme.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
