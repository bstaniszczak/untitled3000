"""The pieces of the agent changes scenario tests (``test_agent_scenarios_ui.py``): a
stand-in for Claude Code that does what the real one does as far as the editor can tell,
and the editor's web pages driven the way a user drives them.

* :class:`ClaudeSession` — the ``claude`` of a terminal the editor started (with a fake
  PTY): it reads the ``--settings`` document from **its own command line** and the token
  from **its own environment**, and sends the HTTP hooks named there (``UserPromptSubmit``,
  ``PreToolUse`` / ``PostToolUse`` for the file tools that have a matcher, ``Stop``) over
  real HTTP; it writes files between the two tool hooks, as Claude Code does; ``connect``
  opens its IDE connection (``tests/fake_claude.FakeClaude``).
* :class:`Dom` — a page of the running editor (the Agent changes list, a diff tab): click
  an element that must exist and be enabled, read an expression. The values come back
  through ``u3k.post`` and are taken out before the page's owner sees them.
"""

from __future__ import annotations

import concurrent.futures
import json
import time
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

from tests.fake_claude import FakeClaude
from tests.ui.conftest import pump
from untitled3000.core.claude_hooks import HOOK_TOKEN_ENV, SETTINGS_FLAG

PROBE = "u3kTestProbe"


class Dom:
    def __init__(self, page: Any, what: str) -> None:
        assert pump(lambda: page.built and page.ready, 30), f"{what}: the page did not load"
        self.page = page
        self.what = what
        self._got: dict[int, Any] = {}
        self._n = 0
        inner = page.on_event

        def event(msg: Any) -> None:
            data = msg.data if msg.type == "message" else None
            if isinstance(data, dict) and PROBE in data:
                self._got[data[PROBE]] = data.get("value")
                return
            inner(msg)

        page.on_event = event

    def js(self, script: str) -> None:
        from untitled3000.ui import webview as shared

        shared.run_script(self.page.web, script)

    def probe(self, expr: str, timeout: float = 10) -> Any:
        """The value of the JavaScript expression ``expr`` in the page."""
        self._n += 1
        n = self._n
        self.js(
            "(function () { var v; try { v = (function () { return " + expr + "; })(); }"
            " catch (e) { v = {error: String(e)}; }"
            f" u3k.post({{{PROBE}: {n}, value: v === undefined ? null : v}}); }})();"
        )
        assert pump(lambda: n in self._got, timeout), f"{self.what}: no answer to {expr}"
        value = self._got.pop(n)
        assert not (isinstance(value, dict) and set(value) == {"error"}), (self.what, value)
        return value

    def until(self, expr: str, check: Callable[[Any], bool], timeout: float = 15) -> Any:
        """Probe ``expr`` until ``check(value)`` (pages work asynchronously)."""
        deadline = time.monotonic() + timeout
        value = None
        while time.monotonic() < deadline:
            value = self.probe(expr)
            if check(value):
                return value
            pump(lambda: False, timeout=0.05)
        raise AssertionError(f"{self.what}: {expr} stayed {value!r}")

    def _act(self, selector: str, index: int, what: str) -> None:
        got = self.probe(
            "(function () {"
            f" var e = document.querySelectorAll({json.dumps(selector)})[{index}];"
            " if (!e) return 'missing'; if (e.disabled) return 'disabled';"
            f" {what} return 'ok'; }})()"
        )
        assert got == "ok", f"{self.what}: {selector} [{index}] is {got}"

    def click(self, selector: str, index: int = 0) -> None:
        """A click on the ``index``-th element matching ``selector``; the element must be
        there and enabled — a user cannot press what is not."""
        self._act(selector, index, "e.click();")

    def dblclick(self, selector: str, index: int = 0) -> None:
        self._act(
            selector,
            index,
            "e.dispatchEvent(new MouseEvent('dblclick', {bubbles: true, cancelable: true}));",
        )

    def enabled(self, selector: str) -> bool:
        """The element matching ``selector`` exists and is not disabled."""
        return bool(
            self.probe(
                "(function () {"
                f" var e = document.querySelector({json.dumps(selector)});"
                " return !!e && !e.disabled; })()"
            )
        )

    def texts(self, selector: str) -> list[str]:
        return list(
            self.probe(
                "Array.prototype.map.call("
                f"document.querySelectorAll({json.dumps(selector)}),"
                " function (e) { return e.textContent; })"
            )
        )


class ClaudeSession:
    def __init__(self, frame: Any, terminal: Any, project: Path, session: str = "s-1") -> None:
        spec = terminal.plan.spec
        argv = list(spec.argv)
        assert SETTINGS_FLAG in argv, f"claude was started without {SETTINGS_FLAG}: {argv}"
        self.hooks: dict[str, Any] = json.loads(argv[argv.index(SETTINGS_FLAG) + 1])["hooks"]
        self.token: str = spec.env[HOOK_TOKEN_ENV]
        self.frame = frame
        self.terminal = terminal
        self.project = project
        self.session = session
        self.sent: list[tuple[str, int]] = []  # (event, HTTP status)
        self.ide: FakeClaude | None = None
        self._pool = concurrent.futures.ThreadPoolExecutor(max_workers=2)
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    # -- hooks ------------------------------------------------------------------------------
    def url(self, event: str, tool: str | None = None) -> str | None:
        """The URL Claude Code posts ``event`` to (a tool hook: only for a tool with a
        matcher — a Bash call sends none)."""
        for group in self.hooks.get(event, []):
            if tool is None or group.get("matcher") == tool:
                return str(group["hooks"][0]["url"])
        return None

    def post_async(
        self, event: str, body: dict[str, Any], tool: str | None = None
    ) -> concurrent.futures.Future[int] | None:
        """Send a hook from a worker (the editor answers on the GUI thread)."""
        url = self.url(event, tool)
        if url is None:
            return None
        data = {"hook_event_name": event, "session_id": self.session, "cwd": str(self.project)}
        data.update(body)
        req = urllib.request.Request(
            url,
            data=json.dumps(data).encode("utf-8"),
            method="POST",
            headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"},
        )

        def send() -> int:
            with self._opener.open(req, timeout=30) as answer:
                answer.read()
                status = int(answer.status)
            self.sent.append((event, status))
            return status

        return self._pool.submit(send)

    def post(self, event: str, body: dict[str, Any], tool: str | None = None) -> int | None:
        """Send a hook and wait for the editor's answer (None: no hook for this tool)."""
        fut = self.post_async(event, body, tool)
        if fut is None:
            return None
        assert pump(fut.done, 30), f"the {event} hook was not answered"
        return fut.result()

    def prompt(self, text: str) -> None:
        """The user sent ``text`` in Claude Code's own prompt box."""
        assert self.post("UserPromptSubmit", {"prompt": text}) == 200

    def stop(self) -> None:
        """Claude Code finished its turn."""
        assert self.post("Stop", {"stop_hook_active": False}) == 200

    def _tool(self, tool: str, path: Path) -> dict[str, Any]:
        return {"tool_name": tool, "tool_input": {"file_path": str(path)}}

    def pre_tool(self, tool: str, path: Path) -> None:
        assert self.post("PreToolUse", self._tool(tool, path), tool) == 200

    def post_tool(self, tool: str, path: Path) -> None:
        assert self.post("PostToolUse", self._tool(tool, path), tool) == 200

    def edit(self, path: Path, text: str, tool: str = "Edit") -> None:
        """A file tool call: ``PreToolUse``, the write, ``PostToolUse``."""
        self.pre_tool(tool, path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="")
        self.post_tool(tool, path)

    def write(self, path: Path, text: str) -> None:
        """The ``Write`` tool (a new file, or a whole file replaced)."""
        self.edit(path, text, tool="Write")

    def bash(self, change: Callable[[], object]) -> None:
        """A Bash call that changes files: no tool hook says which."""
        assert self.url("PreToolUse", "Bash") is None
        change()

    # -- the IDE connection -----------------------------------------------------------------
    def connect(self) -> None:
        """Connect to the editor's bridge as Claude Code does on start."""
        target = self.frame.ext.get("claude_targets").get(self.terminal.id)
        assert target is not None and target.bridge is not None
        self.ide = FakeClaude()
        self.ide.connect(target.bridge.port, target.bridge.auth_token)
        self.ide.initialize()
        hooks = self.frame.ext.get("agent_hooks")
        assert pump(lambda: hooks.connected(self.project), 10)

    def close(self) -> None:
        if self.ide is not None:
            self.ide.close()
            self.ide = None
        self._pool.shutdown(wait=False, cancel_futures=True)
