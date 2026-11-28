"""Test fixture: breaks the v1 import rule (editor internals) — the host warns, it still runs."""

from __future__ import annotations

from untitled3000 import api
from untitled3000.core import commands  # forbidden: not part of untitled3000.api

ACTIVATED: list[str] = []


def activate(ctx: api.PluginContext) -> None:
    ACTIVATED.append(commands.__name__)

    @ctx.command("forbidden.hello", title="Forbidden: Hello")
    def hello(c: api.CommandContext) -> None:
        """Say hello."""
        if c.window is not None:
            c.window.status_message("hello from forbidden")
