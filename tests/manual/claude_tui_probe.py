"""Manual check: the idle heuristic and prompt typing against the real Claude Code TUI.

Not collected by pytest. Starts the real ``claude`` in a pseudo console (the terminal's own
``spawn_pty``) with an **empty temporary** ``CLAUDE_CONFIG_DIR`` — no credentials, the
``ANTHROPIC_*`` / ``CLAUDE*`` variables removed — so a submitted prompt can only end in
Claude Code's "Not logged in" answer; nothing reaches a model, your own configuration is
never read or changed. The screens are rendered with pyte (not a dependency of the
project; ``uv run --with pyte`` provides it for this run only):

    uv run --with pyte python tests/manual/claude_tui_probe.py [folder] [--chip-only]

It prints, with what ``services/terminal/prompt.IdleTracker`` makes of each screen:

1. the onboarding theme picker (nothing seeded) and the folder-trust question (onboarding
   done) — both must be ``blocked`` (a menu's U+276F cursor is not the prompt);
2. the idle screen (onboarding done, folder trusted) — the input box between two rules,
   "Not logged in" in the status line (``blocked`` here; idle with a login);
3. the editor's paste (``paste_payload``, bracketed) of a one-line and a two-line prompt,
   then Enter as a separate keystroke — both must be submitted (the reference
   ``@README.md#L1`` is read: "Read README.md (1 line)"), never left as text in the input;
4. text in the input, then the clear keys (Escape, Escape) — the input must be empty;
5. (``--chip-only`` runs just this part; **nothing is submitted** here) the IDE context
   chip: the editor's bridge (``services/claude_bridge``, its lock file in the temporary
   config folder) with a resumed conversation (a made-up transcript, ``--continue``) —
   after ``selection_changed`` the input line shows ``[⧉ In views.py]`` /
   ``[⧉ 3 lines selected]``, which must count as an **empty** input (the heuristic below
   ignores "Not logged in" for this part); the clear keys on an input with only the chip
   open the **Rewind** dialog (why the editor never types them then, and checks the
   cleared screen before pasting); a prompt replaces typed text: clear keys, the cleared
   screen (chip kept), the paste.

Checked with 2.1.332 (2026-11-29): all five as described; Ctrl+L did not clear the input.
"""

from __future__ import annotations

import dataclasses
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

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
    def __init__(
        self,
        folder: Path,
        seed: dict | None,
        *,
        cfg: Path | None = None,
        extra_env: dict[str, str] | None = None,
        args: tuple[str, ...] = (),
    ) -> None:
        self.cfg = cfg or Path(tempfile.mkdtemp(prefix="u3k-claude-probe-"))
        if seed is not None:
            (self.cfg / ".claude.json").write_text(json.dumps(seed), encoding="utf-8")
        env = {
            k: v
            for k, v in os.environ.items()
            if not k.upper().startswith(("CLAUDE", "ANTHROPIC", "VSCODE_"))
            and k.upper() not in ("TERM_PROGRAM", "TERM_PROGRAM_VERSION")
        }
        env.update(CLAUDE_CONFIG_DIR=str(self.cfg), TERM="xterm-256color", COLORTERM="truecolor")
        env.update(extra_env or {})
        exe = shutil.which("claude") or str(
            Path.home() / ".local" / "bin" / ("claude.exe" if os.name == "nt" else "claude")
        )
        self.pty = spawn_pty([exe, *args], env=env, cwd=str(folder), cols=COLS, rows=ROWS)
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

    def tracker(self, *, logged_in: bool = False) -> IdleTracker:
        t = IdleTracker() if not logged_in else IdleTracker(not_ready_pattern="")
        ls = self.lines()
        t.screen(ScreenReport(tuple(ls), tuple(ls), -1, 0))
        return t

    def show(self, title: str, *, logged_in: bool = False) -> None:
        print(f"===== {title}")
        for i, ln in enumerate(self.lines()):
            if ln:
                print(f"{i:2d}|{ln}")
        st = self.tracker(logged_in=logged_in).state(1e9)
        print(f"-> heuristic: {st.kind} {st.reason!r} draft={st.draft!r}")

    def type_prompt(self, text: str) -> None:
        data, submit = paste_payload(text, bracketed="\x1b[?2004h" in self.raw)
        self.pty.write(data)
        time.sleep(0.15)
        self.settle(0.3, 3)
        if submit:
            self.pty.write("\r")

    def clear_keys(self) -> None:
        for key in CLEAR_INPUT:
            self.pty.write(key)
            time.sleep(CLEAR_KEY_DELAY)
        self.settle(1.0)

    def close(self) -> None:
        self.pty.kill()
        time.sleep(0.5)
        self.pty.close()
        shutil.rmtree(self.cfg, ignore_errors=True)


def basics(folder: Path, trusted: dict[str, Any]) -> None:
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
        c.clear_keys()
        c.show("after the clear keys (empty input)")
    finally:
        c.close()


def _transcript(cfg: Path, folder: Path) -> None:
    """A made-up earlier conversation for ``--continue`` (read locally, never sent)."""
    sid = str(uuid.uuid4())
    project_dir = cfg / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(folder))
    project_dir.mkdir(parents=True)
    records, parent = [], None
    for kind, text in (("user", "an earlier question"), ("assistant", "an earlier answer")):
        uid = str(uuid.uuid4())
        if kind == "user":
            message: dict[str, Any] = {"role": "user", "content": text}
        else:
            message = {
                "id": "msg_" + uid[:8],
                "type": "message",
                "role": "assistant",
                "model": "probe",
                "content": [{"type": "text", "text": text}],
                "stop_reason": "end_turn",
                "stop_sequence": None,
                "usage": {"input_tokens": 1, "output_tokens": 1},
            }
        records.append(
            {
                "parentUuid": parent,
                "isSidechain": False,
                "userType": "external",
                "cwd": str(folder),
                "sessionId": sid,
                "version": "2.1.332",
                "type": kind,
                "message": message,
                "uuid": uid,
                "timestamp": "2026-11-29T10:00:00.000Z",
            }
        )
        parent = uid
    lines = "".join(json.dumps(r) + "\n" for r in records)
    (project_dir / f"{sid}.jsonl").write_text(lines, encoding="utf-8")


def chip_and_replace(folder: Path, trusted: dict[str, Any]) -> None:
    from tests.fake_claude import ThreadDispatcher

    from untitled3000.core.async_bridge import AsyncRuntime
    from untitled3000.core.claude_target import bridge_env, make_target
    from untitled3000.services.claude_bridge import protocol as P
    from untitled3000.services.claude_bridge.placement import DefaultPlacer
    from untitled3000.services.claude_bridge.server import Bridge

    class Host:  # an editor with nothing to say
        def call_tool(self, bridge: Any, call: Any, reply: Any) -> None:
            reply(P.failure("probe"))

        def clients_changed(self, bridge: Any) -> None:
            pass

        def client_gone(self, bridge: Any, client: Any) -> None:
            pass

    views = folder / "views.py"
    views.write_text("".join(f"line_{i} = {i}\n" for i in range(30)), encoding="utf-8")
    cfg = Path(tempfile.mkdtemp(prefix="u3k-claude-probe-"))
    _transcript(cfg, folder)
    rt = AsyncRuntime("probe").start()
    disp = ThreadDispatcher()
    target = make_target(folder, "probe")
    placement = DefaultPlacer(environ={}).place_now(target)
    assert placement is not None
    placement = dataclasses.replace(placement, lock_dir=cfg / "ide")  # never ~/.claude/ide
    bridge = Bridge(rt, disp, Host(), project_root=folder, editor_pid=os.getpid())
    ep = disp.run(lambda: bridge.open_endpoint(placement, target))
    deadline = time.monotonic() + 5
    while not ep.lock_path.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    env = bridge_env(target.with_bridge(bridge.bridge_endpoint(ep), ep.lock_path))
    seed = {"hasCompletedOnboarding": True, "theme": "dark", **trusted}
    c = Claude(folder, seed, cfg=cfg, extra_env=env, args=("--continue",))

    def select(start: tuple[int, int], end: tuple[int, int], text: str = "") -> None:
        payload = P.selection_payload(text=text, file_path=str(views), start=start, end=end)
        disp.run(lambda: bridge.broadcast(lambda ep: P.selection_changed(payload)))
        c.settle(1.5)

    try:
        deadline = time.monotonic() + 30
        while not any(x.initialized for x in bridge.clients()) and time.monotonic() < deadline:
            time.sleep(0.2)
        print("bridge client:", [(x.name, x.version, x.initialized) for x in bridge.clients()])
        c.settle(1.5)
        select((3, 0), (3, 0))
        c.show("caret in views.py: the chip, an empty input", logged_in=True)
        select((2, 0), (5, 0), "line_2 = 2\nline_3 = 3\nline_4 = 4\n")
        c.show("3 lines selected: the chip, an empty input", logged_in=True)
        c.clear_keys()
        c.show("the clear keys with only the chip: the Rewind dialog", logged_in=True)
        c.pty.write("\x1b")
        c.settle(1.0)
        c.show("Escape: back at the prompt", logged_in=True)
        c.type_prompt("@views.py#L3-5 a prompt with only the chip there")  # no Enter
        c.show("the editor's paste after the chip (empty input → no clear keys)", logged_in=True)
        c.clear_keys()  # replace: typed text → clear keys
        t = c.tracker(logged_in=True)
        cleared = t.find_prompt(t.report) if t.report is not None else None
        c.show(f"replace, step 1: the clear keys → the input is {cleared!r}", logged_in=True)
        if cleared == "":
            c.type_prompt("@views.py#L3-5 the replacing prompt")  # no Enter
        c.show("replace, step 2: the paste (never submitted here)", logged_in=True)
    finally:
        c.close()
        disp.run(bridge.stop).result(10)
        rt.shutdown()
        disp.close()
        views.unlink(missing_ok=True)


def main() -> None:
    argv = [a for a in sys.argv[1:] if not a.startswith("--")]
    folder = Path(argv[0] if argv else tempfile.mkdtemp()).resolve()
    readme = folder / "README.md"
    made = not readme.exists()
    if made:
        readme.write_text("probe\n", encoding="utf-8")
    trusted = {"projects": {folder.as_posix(): {"hasTrustDialogAccepted": True}}}
    try:
        if "--chip-only" not in sys.argv:
            basics(folder, trusted)
        chip_and_replace(folder, trusted)
    finally:
        if made:
            readme.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
