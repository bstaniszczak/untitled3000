"""Fixture: reports its environment; imports the package of its environment in-process."""

from __future__ import annotations

import importlib

from untitled3000 import api


def activate(ctx: api.PluginContext) -> None:
    @ctx.command("needs_pkgs.show_environment", kind="text")
    def show_environment(c: api.CommandContext) -> None:
        env = ctx.environment
        try:
            version = importlib.import_module("fakepkg").VERSION
        except ImportError:
            version = "-"
        assert c.view is not None
        c.view.set_text(f"{env.kind} {env.ready} {env.bin_dir is not None} {version}")
