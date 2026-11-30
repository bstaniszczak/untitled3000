"""A plugin with a backend (test fixture) — uses only the stdlib and untitled3000.api; the
backend's code (``backend/``) runs in its own process."""

from __future__ import annotations

from typing import Any

from untitled3000 import api

RESULTS: list[Any] = []  # what the echo command got back (read by the tests)
STATES: list[str] = []
BACKENDS: list[api.Backend] = []


def activate(ctx: api.PluginContext) -> None:
    backend = ctx.backend("main")
    BACKENDS.append(backend)
    backend.on_state(STATES.append)

    @ctx.command("backend_demo.echo")
    def echo(c: api.CommandContext, text: str = "hi") -> None:
        def done(result: Any) -> None:
            RESULTS.append(result)
            if c.window is not None:
                c.window.status_message(f"echo: {result}")

        ctx.run_async(backend.request("echo", {"text": text}, timeout=30), on_done=done)


def deactivate() -> None:
    BACKENDS.clear()
